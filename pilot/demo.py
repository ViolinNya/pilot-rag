from pathlib import Path


PDF_NAME = "Demo - Atlas launch schedule.pdf"
MARKDOWN_NAME = "Demo - Atlas support handbook.md"
QUESTION = "When does the Atlas pilot launch?"
HANDBOOK = b"""# Atlas support handbook

For questions about the Atlas pilot, contact support@example.com.
The support desk reviews pilot requests every weekday at 09:00 UTC.
"""


def demo_documents():
    return [
        (PDF_NAME, "pdf", Path(__file__).with_name("demo-schedule.pdf").read_bytes()),
        (MARKDOWN_NAME, "markdown", HANDBOOK),
    ]
