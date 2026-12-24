"""Builds data/sample_leads.xlsx: made-up people, made-up numbers, for simulated mode only."""
from pathlib import Path

from openpyxl import Workbook

ROWS = [  # name, phone, city, language, platform, simulated behaviour
    ("Aarti Deshmukh", "p:+919800000011", "Andheri", "Marathi", "Facebook", "Books first time"),
    ("Imran Shaikh", "98000 00012", "Thane", "Hindi", "Instagram", "Books later time"),
    ("Priya Nair", "+91-98000-00013", "Borivali", "English", "Facebook", "Undecided"),
    ("Rohit Kadam", "09800000014", "Chembur", "Marathi", "Instagram", "Reschedules"),
    ("Sunita Yadav", "919800000015", "Mulund", "Hindi", "Facebook", "Cancels"),
    ("Vikas Pawar", "9800000016", "Kurla", "Hindi", "Facebook", "Below 10th"),
    ("Neelam Gupta", "9800000017", "Vashi", "Hindi", "Instagram", "Agent elsewhere"),
    ("Sagar Bhosale", "9800000018", "Nashik", "Marathi", "Facebook", "Lives far"),
    ("Farah Khan", "9800000019", "Bandra", "English", "Instagram", "Not interested"),
    ("Deepak Mishra", "9800000020", "Goregaon", "Hindi", "Facebook", "Do not call"),
    ("Kavita Joshi", "9800000021", "Dadar", "Marathi", "Facebook", "Wrong number"),
    ("Manoj Tiwari", "9800000022", "Kandivali", "Hindi", "Instagram", "Asks callback"),
    ("Sneha Kulkarni", "9800000023", "Bandra", "English", "Facebook", "Skips a question"),
    ("Arjun Mehta", "9800000024", "Powai", "English", "Instagram", "Agent overpromises"),
    ("Pooja Sawant", "9800000025", "Ghatkopar", "Marathi", "Facebook", "Wrong time noted"),
    ("Ramesh Iyer", "9800000026", "Malad", "Hindi", "Instagram", "Answers second time"),
    ("Zoya Ansari", "9800000027", "Byculla", "Hindi", "Facebook", "Never answers"),
    ("Nitin Chavan", "9800000028", "Vikhroli", "Marathi", "Facebook", "Books first time"),
    ("Imran S", "+91 98000 00012", "Thane", "Hindi", "Facebook", "Books first time"),   # duplicate number
    ("Geeta Rane", "98000", "Sion", "Marathi", "Instagram", "Books first time"),        # incomplete number
    ("", "9800000030", "Worli", "Hindi", "Facebook", "Books first time"),               # no name
]

book = Workbook()
sheet = book.active
sheet.title = "Leads"
sheet.append(["Full name", "Phone number", "City", "Preferred language", "Platform", "Simulated behaviour"])
for row in ROWS:
    sheet.append(row)
for column, width in zip("ABCDEF", (22, 20, 14, 20, 14, 24)):
    sheet.column_dimensions[column].width = width
sheet.freeze_panes = "A2"
out = Path(__file__).parent.parent / "data" / "sample_leads.xlsx"
out.parent.mkdir(exist_ok=True)
book.save(out)
print(f"Wrote {out}")
