import os
import uuid
import boto3
from botocore.exceptions import ClientError, NoCredentialsError

EXTENSOES_PERMITIDAS = {'pdf', 'png', 'jpg', 'jpeg'}
TAMANHO_MAXIMO_BYTES = 10 * 1024 * 1024


def _obter_cliente_s3():
    return boto3.client('s3', region_name=os.getenv('AWS_REGION', 'us-east-2'))


def _obter_bucket_docs() -> str:
    bucket = os.getenv('S3_BUCKET_DOCS', '').strip()
    if not bucket:
        raise ValueError('Variável S3_BUCKET_DOCS não configurada.')
    return bucket


def validar_arquivo_upload(file_storage) -> tuple[bool, str]:
    if not file_storage or not file_storage.filename:
        return False, 'Arquivo não enviado.'

    extensao = file_storage.filename.rsplit('.', 1)[-1].lower() if '.' in file_storage.filename else ''
    if extensao not in EXTENSOES_PERMITIDAS:
        return False, f'Formato inválido. Aceitos: {", ".join(sorted(EXTENSOES_PERMITIDAS)).upper()}.'

    file_storage.seek(0, os.SEEK_END)
    tamanho = file_storage.tell()
    file_storage.seek(0)

    if tamanho == 0:
        return False, 'O arquivo enviado está vazio.'
    if tamanho > TAMANHO_MAXIMO_BYTES:
        return False, 'O arquivo excede o limite máximo de 10 MB.'

    return True, ''


def upload_documento_privado(file_bytes: bytes, nome_original: str, mime_type: str, tipo_doc: str, cracha: int, codigo_edital: str) -> str | None:
    extensao = nome_original.rsplit('.', 1)[-1].lower() if '.' in nome_original else 'bin'
    sufixo = uuid.uuid4().hex[:8]
    edital_limpo = str(codigo_edital or 'geral').strip().lower()
    chave_s3 = f'docs/{edital_limpo}/{cracha}/{tipo_doc}-{sufixo}.{extensao}'

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        cliente.put_object(
            Bucket=bucket,
            Key=chave_s3,
            Body=file_bytes,
            ContentType=mime_type or 'application/octet-stream',
        )
        return chave_s3
    except (ClientError, NoCredentialsError, ValueError):
        return None


def gerar_url_assinada_documento(chave_s3: str, expiracao_segundos: int = 3600) -> str | None:
    chave = str(chave_s3 or '').strip()
    if not chave:
        return None

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        return cliente.generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket, 'Key': chave},
            ExpiresIn=expiracao_segundos,
        )
    except (ClientError, NoCredentialsError, ValueError):
        return None