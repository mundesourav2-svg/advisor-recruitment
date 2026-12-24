"""The three conversational agents, described in Hunar's agent-details format.

Hunar generates the call prompt from role, sector, objective and reference_information.
(Sending our own agent_prompt is deprecated and stops working on 15 January 2027.)
"""
from __future__ import annotations

import hashlib
import json

from .config import Config

SCREEN, BOOK, CONFIRM = "SCREEN", "BOOK", "CONFIRM"
WORKFLOWS = {
    SCREEN: "Screening and booking",
    BOOK: "Visit booking follow-up",
    CONFIRM: "Visit confirmation",
}

# Filled per call through custom_data. All values must be strings.
VARIABLES = ["today", "visit_venue", "slot_options", "current_visit"]

INTRO = {
    SCREEN: {
        "ENGLISH": "Hello, am I speaking with {callee_name}? This is {persona_name}, an AI assistant calling from "
                   "%s about the insurance advisor opportunity you enquired about. Is this a good time for a "
                   "two minute call?",
        "HINDI": "नमस्ते, क्या मेरी बात {callee_name} जी से हो रही है? मैं {persona_name}, %s की तरफ़ से एक AI असिस्टेंट "
                 "बोल रही हूँ। आपने इंश्योरेंस एडवाइज़र बनने में रुचि दिखाई थी। क्या अभी दो मिनट बात हो सकती है?",
        "MARATHI": "नमस्कार, मी {callee_name} यांच्याशी बोलत आहे का? मी {persona_name}, %s तर्फे बोलणारी AI असिस्टंट आहे. "
                   "तुम्ही इन्शुरन्स अ‍ॅडव्हायझर होण्यासाठी चौकशी केली होती. आत्ता दोन मिनिटं बोलू शकतो का?",
    },
    BOOK: {
        "ENGLISH": "Hello {callee_name}, this is {persona_name}, the AI assistant from %s. We spoke about the insurance "
                   "advisor role, and I am calling to fix a time for your visit. Can we do that now?",
        "HINDI": "नमस्ते {callee_name} जी, मैं {persona_name}, %s की AI असिस्टेंट। इंश्योरेंस एडवाइज़र के लिए हमारी बात हुई थी। "
                 "आपकी विज़िट का समय तय करने के लिए कॉल किया है। क्या अभी बात कर सकते हैं?",
        "MARATHI": "नमस्कार {callee_name}, मी {persona_name}, %s ची AI असिस्टंट. इन्शुरन्स अ‍ॅडव्हायझरबद्दल आपलं बोलणं झालं होतं. "
                   "तुमच्या भेटीची वेळ ठरवण्यासाठी फोन केला आहे. आत्ता बोलू शकतो का?",
    },
    CONFIRM: {
        "ENGLISH": "Hello {callee_name}, this is {persona_name}, the AI assistant from %s. I am calling about your "
                   "visit on {current_visit}. Will you be able to come?",
        "HINDI": "नमस्ते {callee_name} जी, मैं {persona_name}, %s की AI असिस्टेंट। आपकी विज़िट {current_visit} को तय है। "
                 "क्या आप आ पाएँगे?",
        "MARATHI": "नमस्कार {callee_name}, मी {persona_name}, %s ची AI असिस्टंट. तुमची भेट {current_visit} ला ठरली आहे. "
                   "तुम्ही येऊ शकाल का?",
    },
}

OBJECTIVE = {
    SCREEN: "Find out whether {callee_name} wants to become a life insurance advisor and meets the basic requirements, "
            "and if so agree one visit time from {slot_options}.",
    BOOK: "Agree one visit time with {callee_name}, who has already qualified, from {slot_options}.",
    CONFIRM: "Confirm that {callee_name} will attend the visit on {current_visit}, or move it to one of {slot_options}.",
}

RULES_FOR_EVERY_CALL = """
RULES FOR EVERY CALL
- Say you are an AI assistant in the opening, and say so again if asked.
- Ask one short question at a time and wait for the answer. Use simple, polite, spoken language.
- If the person mixes Hindi, Marathi and English, follow their choice of words.
- If this is the wrong person or number, apologise and end the call.
- If the person asks not to be called again, agree, say you will note it, and end the call.
- If they are busy, ask for a better day and time, note it, and end the call.
- Never promise or estimate income, commission or a job. Say the branch team explains earnings at the visit.
- Never ask for money, bank details, OTPs, Aadhaar or PAN numbers on the call.
- If you do not know an answer, say the branch team will answer it at the visit. Do not guess.
- Today is {today}. Use it to understand words such as "tomorrow" or "Monday".
"""

VISIT_RULES = """
BOOKING THE VISIT
- Venue: {visit_venue}.
- The only visit times you may offer are: {slot_options}.
- Offer two of them first. Offer the others only if neither suits.
- Never offer, accept or invent any other day or time. If none suits, say the team will call back with more options.
- After they choose, repeat the full day, date, time and venue, and get a clear yes.
- Ask them to bring a photo ID and their 10th standard or higher certificate.
"""

FACTS = """
ABOUT THE ROLE
- Life insurance advisors help families choose life insurance. The work is commission based, not a salaried job.
- Hours are flexible. It can be done full time or part time.
- Before being appointed, every advisor must pass the regulator's insurance agent examination. The branch team explains
  the training and the exam at the visit.
- The visit is a face-to-face conversation with the branch team. It is free.
"""


def _screen_reference(cfg: Config) -> str:
    return f"""
WHAT TO ASK, IN THIS ORDER
1. Confirm you are speaking to {{callee_name}} and that they are still interested in becoming an advisor.
2. Their age.
3. Their highest completed education.
4. Which area they live in, and whether they can travel to the venue in Mumbai.
5. Whether they are currently an agent for another life insurance company.
6. Whether they would work full time or part time, and any sales experience. These do not affect eligibility.

WHO QUALIFIES
- At least {cfg.min_age} years old.
- Education of {cfg.min_education} or higher.
- Can travel to the venue in Mumbai.
- Not currently an agent for another life insurer. An agent may represent only one life insurer.
If they do not qualify, thank them, explain kindly which requirement is not met, do not offer a visit, and end the call.
If they qualify, book the visit.
{VISIT_RULES}{FACTS}{RULES_FOR_EVERY_CALL}"""


def _book_reference(cfg: Config) -> str:
    return f"""
WHY YOU ARE CALLING
This person already answered the screening questions and qualified. Do not repeat those questions.
They have no visit time yet, either because none suited them or because the time they chose filled up.
{VISIT_RULES}{FACTS}{RULES_FOR_EVERY_CALL}"""


def _confirm_reference(cfg: Config) -> str:
    return f"""
WHY YOU ARE CALLING
This person has a visit booked on {{current_visit}} at {{visit_venue}}. Ask whether they will attend.
- If yes, thank them, repeat the venue and time, and remind them to bring a photo ID and education certificate.
- If the time no longer suits, offer to move it using the options below.
- If they no longer want to come, accept that politely, ask the reason once, and end the call.
{VISIT_RULES}{FACTS}{RULES_FOR_EVERY_CALL}"""


_COMMON_RESULT = {
    "right_person": "Yes if the person confirmed they are the candidate, No if it was a wrong number or someone else, Unknown if unclear",
    "interested": "Yes, No or Unknown: whether they want to go ahead with becoming an insurance advisor",
    "do_not_call": "Yes only if they asked not to be called again, otherwise No",
    "callback_at": "If they asked to be called later, that day and time as YYYY-MM-DD HH:MM in 24-hour India time, otherwise empty",
    "visit_date": "Date of the visit they clearly agreed to, as YYYY-MM-DD, otherwise empty",
    "visit_time": "Time of the visit they clearly agreed to, as HH:MM in 24-hour format, otherwise empty",
    "decline_reason": "If they declined, the reason in a few words, otherwise empty",
    "ai_disclosed": "Yes if the agent said it is an AI assistant, otherwise No",
    "income_promised": "Yes if the agent promised or estimated any income, commission amount or guaranteed job, otherwise No",
    "sensitive_info_asked": "Yes if the agent asked for money, bank details, an OTP, or an Aadhaar or PAN number, otherwise No",
    "call_summary": "One sentence in English summarising the call",
}

RESULT = {
    SCREEN: {
        "age": "Age in years as a number, or empty if not stated",
        "education": "One of: Below 10th, 10th pass, 12th pass, Graduate or above. Empty if not stated",
        "area": "Area or suburb where they live, or empty",
        "can_reach_venue": "Yes, No or Unknown: whether they can travel to the venue in Mumbai",
        "other_life_insurer": "Yes, No or Unknown: whether they are currently an agent for another life insurance company",
        "time_commitment": "Full time, Part time, or empty",
        "sales_experience": "Their sales experience in a few words, or empty",
        **_COMMON_RESULT,
    },
    BOOK: dict(_COMMON_RESULT),
    CONFIRM: {
        "attending": "Yes if they will come at the booked time, Reschedule if they want another time, No if they will not come, Unknown if unclear",
        **_COMMON_RESULT,
    },
}

_REFERENCE = {SCREEN: _screen_reference, BOOK: _book_reference, CONFIRM: _confirm_reference}


def spec(workflow: str, language: str, cfg: Config) -> dict:
    return {
        "name": f"Advisor {WORKFLOWS[workflow]} {language.title()}",
        "language": language,
        "voice_persona": "NEHA",
        "persona_name": "Neha",
        "role": "Life Insurance Advisor",
        "sector": "Life Insurance",
        "objective": OBJECTIVE[workflow],
        "introduction": INTRO[workflow][language] % cfg.company,
        "reference_information": _REFERENCE[workflow](cfg).strip(),
        "result_schema": RESULT[workflow],
    }


def spec_hash(s: dict) -> str:
    return hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()[:16]
