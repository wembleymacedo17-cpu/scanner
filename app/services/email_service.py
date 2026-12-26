import mimetypes
import os
from email.message import EmailMessage
from io import BytesIO

import boto3
from botocore.exceptions import ClientError, NoCredentialsError


def _obter_cliente_ses():
    return boto3.client('ses', region_name=os.getenv('AWS_REGION', 'us-east-2'))


def enviar_email_detalhado(
    destinatarios: str | list[str],
    assunto: str,
    corpo: str,
    anexo: BytesIO | bytes | None = None,
    nome_anexo: str | None = None,
    html_body: str | None = None,
) -> tuple[bool, str]:
    remetente = os.getenv('EMAIL_REMETENTE', '').strip()
    nome_remetente = os.getenv('NOME_REMETENTE', 'Kits Escolares Funfarme').strip()

    if not remetente:
        return False, 'Variável EMAIL_REMETENTE não configurada no .env.'

    lista_dest = [destinatarios] if isinstance(destinatarios, str) else list(destinatarios)
    lista_dest = [d.strip() for d in lista_dest if d and d.strip()]
    if not lista_dest:
        return False, 'Nenhum destinatário válido informado.'

    origem = f'{nome_remetente} <{remetente}>' if nome_remetente else remetente

    msg = EmailMessage()
    msg['Subject'] = assunto
    msg['From'] = origem
    msg['To'] = ', '.join(lista_dest)
    msg.set_content(corpo)

    if html_body:
        msg.add_alternative(html_body, subtype='html')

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
        cliente = _obter_cliente_ses()
        cliente.send_raw_email(
            Source=remetente,
            Destinations=lista_dest,
            RawMessage={'Data': msg.as_bytes()},
        )
        return True, ''
    except (ClientError, NoCredentialsError) as exc:
        return False, f'Erro AWS SES: {exc}'
    except Exception as exc:
        return False, f'Falha ao enviar e-mail via AWS SES: {exc}'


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