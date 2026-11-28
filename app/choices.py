"""Dropdown options for the profile form.

Course/semester limits are assumptions based on the programmes named in the university's
notices. Check them against the official scheme and syllabus pages and adjust.
"""

COURSES = ["B.Tech", "BCA", "BBA", "B.Com", "BSW", "B.Sc", "BA", "B.Voc",
           "M.Tech", "MCA", "MBA", "M.Sc", "MA",
           "PG Diploma", "Diploma", "Ph.D."]

# Ph.D. has no semesters, so it is not listed here.
MAX_SEMESTER = {"B.Tech": 8, "M.Tech": 4, "MCA": 4, "MBA": 4, "M.Sc": 4, "B.Sc": 6,
                "BA": 6, "MA": 4, "B.Voc": 6, "PG Diploma": 2, "Diploma": 2,
                # added from the university's programme list; the pages don't state durations,
                # so these allow up to 8 (NEP four-year option). Tighten after checking the scheme.
                "BCA": 8, "BBA": 8, "B.Com": 8, "BSW": 8}

DEPARTMENTS = [
    "Computer Science and Engineering", "Computer Science and Applications",
    "Electrical Engineering", "Electronics Engineering", "Mechanical Engineering",
    "Civil Engineering", "Management Studies", "Environmental Sciences", "Physics",
    "Chemistry", "Mathematics", "Communication & Media Technology", "Life Sciences",
    "Centre for Energy Studies", "Literature & Languages", "Business Studies",
    "Community College of Skill Development",
    "Other / affiliated institute programme",
]

# The university issues different notices for its own departments (UTDs) and for
# affiliated institutes, so we need to know which one the student belongs to.
INSTITUTION_TYPES = [
    ("utd", "University Teaching Department (J.C. Bose UST campus)"),
    ("affiliated", "Affiliated institute / college"),
]

RESIDENCE = [
    ("hostel", "Hostel"),
    ("day_bus", "Day scholar, uses university bus"),
    ("day_own", "Day scholar, own transport"),
]

GENDERS = ["Female", "Male", "Other", "Prefer not to say"]

# Optional and sensitive: only used to match scholarship notices.
CATEGORIES = ["General", "OBC", "SC", "ST", "EWS", "Other"]
INCOME_BANDS = ["Below 2.5 lakh", "2.5 to 5 lakh", "5 to 8 lakh", "Above 8 lakh"]
