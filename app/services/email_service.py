import base64
import json
import os
import urllib.error
import urllib.request
from io import BytesIO

BREVO_API_URL = 'https://api.brevo.com/v3/smtp/email'


def enviar_email_detalhado(
    destinatarios: str | list[str],
    assunto: str,
    corpo: str,
    anexo: BytesIO | bytes | None = None,
    nome_anexo: str | None = None,
    html_body: str | None = None,
) -> tuple[bool, str]:
    api_key = os.getenv('SENHA_KEY', '').strip()
    remetente = (
        os.getenv('EMAIL_REMETENTE', '').strip()
        or os.getenv('LOGIN_SMTP', '').strip()
    )
    nome_remetente = os.getenv('NOME_REMETENTE', 'Kits Escolares Funfarme').strip()

    if not api_key:
        return False, 'Variável SENHA_KEY (chave API Brevo xkeysib-...) não configurada no .env.'
    if not remetente:
        return False, 'Variável EMAIL_REMETENTE não configurada no .env.'

    lista_dest = [destinatarios] if isinstance(destinatarios, str) else list(destinatarios)
    lista_dest = [d.strip() for d in lista_dest if d and d.strip()]
    if not lista_dest:
        return False, 'Nenhum destinatário válido informado.'

    payload: dict = {
        'sender': {
            'name': nome_remetente,
            'email': remetente,
        },
        'to': [{'email': email} for email in lista_dest],
        'subject': assunto,
        'textContent': corpo,
    }

    if html_body:
        payload['htmlContent'] = html_body

    if anexo is not None and nome_anexo:
        if isinstance(anexo, BytesIO):
            anexo.seek(0)
            conteudo = anexo.read()
            anexo.seek(0)
        else:
            conteudo = anexo

        payload['attachment'] = [
            {
                'name': nome_anexo,
                'content': base64.b64encode(conteudo).decode('ascii'),
            }
        ]

    req = urllib.request.Request(
        BREVO_API_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'accept': 'application/json',
            'api-key': api_key,
            'content-type': 'application/json',
        },
        method='POST',
    )

    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if 200 <= resp.status < 300:
                return True, ''
            return False, f'Brevo API retornou status HTTP {resp.status}.'
    except urllib.error.HTTPError as exc:
        detalhe = exc.read().decode('utf-8', errors='replace')
        return False, f'Erro HTTP {exc.code} na API Brevo: {detalhe}'
    except Exception as exc:
        return False, f'Falha ao conectar na API Brevo: {exc}'


def enviar_email(
    destinatarios: str | list[str],
    assunto: str,
    corpo: str,
    anexo: BytesIO | bytes | None = None,
    nome_anexo: str | None = None,
    html_body: str | None = None,
) -> bool:
    ok, _ = enviar_email_detalhado(
        destinatarios=destinatarios,
        assunto=assunto,
        corpo=corpo,
        anexo=anexo,
        nome_anexo=nome_anexo,
        html_body=html_body,
    )
    return ok