import smtplib
import os
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from sqlalchemy.orm import Session
from app.models import SystemSetting, EmailTemplate

logger = logging.getLogger(__name__)

def get_smtp_config(db: Session) -> dict:
    """
    Retrieve SMTP configurations.
    Priority: Database (system_settings table, key="smtp_config") -> Environment variables
    """
    config = {
        "host": "localhost",
        "port": 587,
        "username": "",
        "password": "",
        "sender_email": "No-Reply@domain.com",
        "sender_name": "KIM ERP",
        "use_tls": True,
        "use_ssl": False
    }

    try:
        db_setting = db.query(SystemSetting).filter(SystemSetting.key == "smtp_config").first()
        if db_setting and isinstance(db_setting.value, dict):
            val = db_setting.value
            config["host"] = val.get("host") or config["host"]
            config["port"] = int(val.get("port") or config["port"])
            config["username"] = val.get("username") or config["username"]
            config["password"] = val.get("password") or config["password"]
            config["sender_email"] = val.get("sender_email") or config["sender_email"]
            config["sender_name"] = val.get("sender_name") or config["sender_name"]
            config["use_tls"] = val.get("use_tls", True)
            config["use_ssl"] = val.get("use_ssl", False)
            return config
    except Exception as e:
        logger.error(f"Error fetching SMTP config from DB: {str(e)}")

    # Fallback to Environment Variables
    config["host"] = os.getenv("SMTP_HOST") or config["host"]
    config["port"] = int(os.getenv("SMTP_PORT") or config["port"])
    config["username"] = os.getenv("SMTP_USER") or config["username"]
    config["password"] = os.getenv("SMTP_PASSWORD") or config["password"]
    config["sender_email"] = os.getenv("SMTP_SENDER_EMAIL") or config["sender_email"]
    config["sender_name"] = os.getenv("SMTP_SENDER_NAME") or config["sender_name"]
    config["use_tls"] = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    config["use_ssl"] = os.getenv("SMTP_USE_SSL", "false").lower() == "true"

    return config


def _connect_smtp(config: dict):
    """Establish and authenticate an SMTP connection using the given config."""
    import ssl
    if config["use_ssl"]:
        try:
            context = ssl.create_default_context()
            server = smtplib.SMTP_SSL(config["host"], config["port"], context=context, timeout=15)
        except Exception as ssl_err:
            logger.warning(f"Secure SSL context failed, trying unverified context: {ssl_err}")
            context = ssl._create_unverified_context()
            server = smtplib.SMTP_SSL(config["host"], config["port"], context=context, timeout=15)
    else:
        server = smtplib.SMTP(config["host"], config["port"], timeout=15)
        server.ehlo()
        if config["use_tls"]:
            try:
                context = ssl.create_default_context()
                server.starttls(context=context)
            except Exception as tls_err:
                logger.warning(f"Secure STARTTLS context failed, trying unverified context: {tls_err}")
                context = ssl._create_unverified_context()
                server.starttls(context=context)
            server.ehlo()

    if config["username"] and config["password"]:
        server.login(config["username"], config["password"])
    return server


def _format_smtp_error(e: Exception, config: dict) -> Exception:
    """Map raw SMTP exceptions to descriptive user-facing errors."""
    err_msg = str(e)
    if "Authentication failed" in err_msg or "Username and Password not accepted" in err_msg or "authentication failed" in err_msg.lower() or "authentication unsuccessful" in err_msg.lower():
        return Exception("Invalid SMTP username or password.")
    elif "timed out" in err_msg or "timeout" in err_msg.lower():
        return Exception(f"Connection timed out. Check host '{config['host']}' and port {config['port']}.")
    elif "Connection refused" in err_msg or "connection refused" in err_msg.lower():
        return Exception(f"Connection refused. Port {config['port']} might be blocked on host '{config['host']}'.")
    return Exception(f"{type(e).__name__}: {err_msg}")


def send_email(
    db: Session,
    to_email: str,
    subject: str,
    body_html: str,
    attachment_bytes: bytes = None,
    attachment_filename: str = None,
    explicit_config: dict = None,
    cc_emails: list = None,
    server=None
):
    """
    Send an email with optional attachment using SMTP configurations.
    If an active `server` connection is provided, it is reused and left open.
    """
    if not to_email or "@" not in to_email:
        logger.error(f"Invalid recipient email address: {to_email}")
        raise ValueError("Invalid recipient email address")

    config = explicit_config or get_smtp_config(db)
    
    # Construct MIME message
    msg = MIMEMultipart("alternative" if not attachment_bytes else "mixed")
    msg["Subject"] = subject
    msg["From"] = f'"{config["sender_name"]}" <{config["sender_email"]}>'
    msg["To"] = to_email

    # Parse and set CC recipients
    cc_list = []
    if cc_emails:
        if isinstance(cc_emails, str):
            cc_list = [c.strip() for c in cc_emails.split(",") if c.strip() and "@" in c]
        elif isinstance(cc_emails, list):
            for item in cc_emails:
                if isinstance(item, str):
                    for sub in item.split(","):
                        sub = sub.strip()
                        if sub and "@" in sub and sub not in cc_list:
                            cc_list.append(sub)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)

    # Rich HTML body
    part_html = MIMEText(body_html, "html", "utf-8")
    
    if attachment_bytes:
        # Attach HTML body first
        body_part = MIMEMultipart("alternative")
        body_part.attach(part_html)
        msg.attach(body_part)
        
        # Attach binary file
        part_file = MIMEBase("application", "octet-stream")
        part_file.set_payload(attachment_bytes)
        encoders.encode_base64(part_file)
        part_file.add_header(
            "Content-Disposition",
            f'attachment; filename="{attachment_filename or "document.pdf"}"'
        )
        msg.attach(part_file)
    else:
        msg.attach(part_html)

    own_connection = server is None
    try:
        if own_connection:
            server = _connect_smtp(config)

        envelope_recipients = [to_email] + [c for c in cc_list if c.lower() != to_email.lower()]
        server.sendmail(config["sender_email"], envelope_recipients, msg.as_string())
        if own_connection:
            server.quit()
        logger.info(f"Email successfully sent to {to_email} (CC: {cc_list}): {subject}")
        return True
    except Exception as e:
        logger.error(f"Failed to send email to {to_email}: {str(e)}")
        raise _format_smtp_error(e, config)


def send_template_email(
    db: Session,
    to_email: str,
    template_name: str,
    variables: dict,
    attachment_bytes: bytes = None,
    attachment_filename: str = None,
    explicit_config: dict = None,
    server=None,
    template=None
):
    """
    Fetch an email template from the database, interpolate it with variables, and dispatch.
    """
    if template is None:
        template = db.query(EmailTemplate).filter(EmailTemplate.name == template_name).first()
        if not template:
            try:
                from app.routers.admin_settings import seed_email_templates
                seed_email_templates(db)
                template = db.query(EmailTemplate).filter(EmailTemplate.name == template_name).first()
            except Exception as seed_err:
                logger.warning(f"Could not auto-seed email templates: {seed_err}")

    if template:
        # Safe placeholder replacement using format dictionary
        try:
            # Interpolate variables safely
            subject = template.subject.format(**variables)
            body_html = template.body_html.format(**variables)
        except KeyError as ke:
            logger.warning(f"Template placeholder mismatch for key: {str(ke)}. Falling back to simple replacement.")
            # Fallback string replace just in case of formatting key errors
            subject = template.subject
            body_html = template.body_html
            for k, v in variables.items():
                subject = subject.replace(f"{{{k}}}", str(v))
                body_html = body_html.replace(f"{{{k}}}", str(v))
    else:
        # Fallback template if missing in DB
        subject = f"Notification: {template_name.replace('_', ' ').title()}"
        items_html = "".join([f"<li><strong>{k.replace('_', ' ').title()}:</strong> {v}</li>" for k, v in variables.items() if k != "action_url"])
        body_html = f"<div style='font-family: sans-serif; padding: 20px; color: #333;'><h3>{subject}</h3><ul>{items_html}</ul></div>"

    return send_email(
        db=db,
        to_email=to_email,
        subject=subject,
        body_html=body_html,
        attachment_bytes=attachment_bytes,
        attachment_filename=attachment_filename,
        explicit_config=explicit_config,
        server=server
    )
