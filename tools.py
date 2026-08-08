"""
The agent's toolbox.

Each tool is two things:
  1. A SCHEMA  -> what the model sees (name, description, parameters).
     The description is how the model decides WHEN to use the tool, so write it well.
  2. A FUNCTION -> the real code that runs when the model asks for that tool.

The schemas use the OpenAI-style "function" shape, because that's what Groq speaks
(and most other providers too). If you switch providers, the JSON schema inside
"parameters" usually stays exactly the same — only the wrapper changes.

TOOL_SCHEMAS is the menu handed to the model.
TOOL_FUNCTIONS maps a tool name to the function that does the work.
"""

import os
import datetime
from groq import Groq
from dotenv import load_dotenv

import config

load_dotenv()

# One shared client for tools that need to call the model (e.g. research).
# Groq() reads GROQ_API_KEY from the environment — never pass a key here.
_client = Groq()


# ---------------------------------------------------------------------------
# TOOL 1 — research
# ---------------------------------------------------------------------------

research_schema = {
    "type": "function",
    "function": {
        "name": "research",
        "description": (
            "Research a topic using real-time web search and return a short, "
            "factual set of notes about it. Use this when you need information "
            "before writing anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "The subject to research, e.g. 'the James Webb telescope'.",
                }
            },
            "required": ["topic"],
        },
    },
}


def research(topic: str) -> str:
    """
    Return notes about `topic`, grounded in real web search results.

    Uses Groq's "groq/compound" system, which has a built-in web search
    tool (powered by Tavily) instead of just answering from the model's
    training data. This means it can find current, real information —
    not just what the model happened to memorize during training.
    """
    prompt = (
        f"Research this topic using web search: {topic}.\n"
        "Write concise, factual research notes based on what you find. "
        "Use short paragraphs or bullets. No preamble, just the notes."
    )
    resp = _client.chat.completions.create(
        model="groq/compound",
        max_tokens=config.MAX_TOKENS,
        messages=[{"role": "user", "content": prompt}],
    )
    return resp.choices[0].message.content


# ---------------------------------------------------------------------------
# TOOL 2 — save_note  (fully working, nothing to change)
# ---------------------------------------------------------------------------

save_note_schema = {
    "type": "function",
    "function": {
        "name": "save_note",
        "description": (
            "Save text to a note file so it can be reused later. "
            "Use this to store research findings before writing a summary."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "File name only, e.g. 'webb-notes.md'. No folders.",
                },
                "content": {
                    "type": "string",
                    "description": "The text to save.",
                },
            },
            "required": ["filename", "content"],
        },
    },
}


def save_note(filename: str, content: str) -> str:
    """Write `content` to notes/<filename>. Stays inside the notes folder on purpose."""
    os.makedirs(config.NOTES_DIR, exist_ok=True)

    # Safety: strip any path tricks so a note can only ever land in notes/.
    safe_name = os.path.basename(filename)
    path = os.path.join(config.NOTES_DIR, safe_name)

    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return f"Saved {len(content)} characters to {path}"


# ---------------------------------------------------------------------------
# TOOL 3 — send_email  (dry-run by default; the approval gate protects it)
# ---------------------------------------------------------------------------

send_email_schema = {
    "type": "function",
    "function": {
        "name": "send_email",
        "description": (
            "Send an email summary to a recipient. "
            "Use this as the final step once the notes are ready."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "Recipient email address."},
                "subject": {"type": "string", "description": "Email subject line."},
                "body": {"type": "string", "description": "The full email body."},
            },
            "required": ["to", "subject", "body"],
        },
    },
}


def _markdown_to_html(text: str) -> str:
    """
    Small helper: converts simple markdown (the kind the model naturally
    writes — **bold**, "- " bullets, blank-line paragraphs) into basic
    HTML so it renders properly in an email client instead of showing
    raw asterisks and dashes.
    """
    import re

    lines = text.split("\n")
    html_lines = []
    in_list = False

    for line in lines:
        stripped = line.strip()

        # bullet point
        if stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                html_lines.append("<ul>")
                in_list = True
            item = stripped[2:]
            item = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", item)
            html_lines.append(f"<li>{item}</li>")
            continue
        else:
            if in_list:
                html_lines.append("</ul>")
                in_list = False

        if stripped == "":
            html_lines.append("<br>")
            continue

        # bold text
        formatted = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", stripped)
        html_lines.append(f"<p>{formatted}</p>")

    if in_list:
        html_lines.append("</ul>")

    return "\n".join(html_lines)


def send_email(to: str, subject: str, body: str) -> str:
    """
    Sends a real, nicely formatted HTML email via SMTP (Gmail by default).

    The model writes the body in simple markdown (**bold**, "- " bullets);
    this function converts that to HTML so it renders properly instead of
    showing raw asterisks and dashes in the inbox. A plain-text fallback
    is included too, for email clients that don't render HTML.

    Gated behind the human approval gate in agent.py.
    """
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "465"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASS")

    if not smtp_user or not smtp_pass:
        return "ERROR: SMTP_USER / SMTP_PASS missing in .env — cannot send real email."

    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart

    html_body = _markdown_to_html(body)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = to

    # Plain-text fallback first, HTML second (email clients prefer the last part)
    msg.attach(MIMEText(body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_user, [to], msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_user, [to], msg.as_string())
    except Exception as e:
        return f"ERROR: failed to send email — {e}"

    when = datetime.datetime.now().strftime("%H:%M:%S")
    return f"Email sent to {to} at {when} (subject: '{subject}')"


# ---------------------------------------------------------------------------
# Registries the agent uses.
# ---------------------------------------------------------------------------

TOOL_SCHEMAS = [research_schema, save_note_schema, send_email_schema]

TOOL_FUNCTIONS = {
    "research": research,
    "save_note": save_note,
    "send_email": send_email,
}
