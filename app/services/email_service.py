import mimetypes
import os
import smtplib
from email.message import EmailMessage
from io import BytesIO


def enviar_email(
    destinatarios: str | list[str],
    assunto: str,
    corpo: str,
    anexo: BytesIO | bytes | None = None,
    nome_anexo: str | None = None,
) -> bool:
    smtp_server = os.getenv('SERVIDOR_BREVO', '').strip()
    smtp_port_raw = os.getenv('PORTA_BREVO', '587').strip()
    login_smtp = os.getenv('LOGIN_SMTP', '').strip()
    senha_smtp = os.getenv('SENHA_KEY', '').strip()
    remetente = (os.getenv('EMAIL_REMETENTE', '').strip() or login_smtp)

    if not smtp_server or not login_smtp or not senha_smtp or not remetente:
        return False

    lista_dest = [destinatarios] if isinstance(destinatarios, str) else list(destinatarios)
    lista_dest = [d.strip() for d in lista_dest if d and d.strip()]
    if not lista_dest:
        return False

    msg = EmailMessage()
    msg['Subject'] = assunto
    msg['From'] = remetente
    msg['To'] = ', '.join(lista_dest)
    msg.set_content(corpo)

    if anexo is not None and nome_anexo:
        if isinstance(anexo, BytesIO):
            anexo.seek(0)
            conteudo = anexo.read()
            anexo.seek(0)
        else:
            conteudo = anexo

        tipo_mime, _ = mimetypes.guess_type(nome_anexo)
        tipo_mime = tipo_mime or 'application/octet-stream'
        maintype, subtype = tipo_mime.split('/', 1)
        msg.add_attachment(conteudo, maintype=maintype, subtype=subtype, filename=nome_anexo)

    try:
        with smtplib.SMTP(smtp_server, int(smtp_port_raw), timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(login_smtp, senha_smtp)
            server.send_message(msg)
        return True
    except Exception:
        return False