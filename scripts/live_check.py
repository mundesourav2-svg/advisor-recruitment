"""Check a real Hunar account from your own machine. Places no calls.

    python -m scripts.live_check            list numbers and agents (changes nothing)
    python -m scripts.live_check --agents   also create or update the three agents and check their prompts

The key is read from .env. It is never printed.
"""
import asyncio
import sys

from app import agents, config, evals
from app.hunar import HunarClient, HunarError, HunarUnreachable


async def main() -> int:
    cfg = config.load()
    if not cfg.api_key:
        print("Set HUNAR_API_KEY in .env first.")
        return 1
    client = HunarClient(cfg.base_url, cfg.api_key)
    try:
        numbers = await client.list_numbers()
        print(f"Key accepted. {len(numbers)} active phone number(s) on the account.")
        for n in numbers:
            print(f"  {n['phone_number']}  {n.get('location') or ''}")
        if "--agents" not in sys.argv:
            return 0
        failed = False
        for n, workflow in enumerate(agents.WORKFLOWS, 1):
            spec = agents.spec(workflow, cfg.default_language, cfg)
            print(f"\nAgent {n} of {len(agents.WORKFLOWS)}: {spec['name']}. Hunar is writing it, please wait...", flush=True)
            try:
                agent = await client.save_agent(spec)
            except (HunarError, HunarUnreachable) as exc:
                failed = True
                print(f"  fail    {exc}", flush=True)
                continue
            for check in evals.check_agent(workflow, agent, spec):
                failed |= check["result"] == "fail"
                print(f"  {check['result']:7} {check['name']}  {check['detail']}", flush=True)
        print("\nSome checks failed. Send a screenshot of this window." if failed else "\nALL GOOD. The agents are ready to make calls.")
        return int(failed)
    except (HunarError, HunarUnreachable) as exc:
        print(f"Hunar said: {exc}")
        return 1
    finally:
        await client.http.aclose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
