import os
import re
import uuid
import boto3
from botocore.exceptions import ClientError, NoCredentialsError
import json
from io import BytesIO
from PIL import Image, ImageOps


EXTENSOES_PERMITIDAS = {'pdf', 'png', 'jpg', 'jpeg', 'webp'}
EXTENSOES_IMAGEM_KIT = {'.png', '.jpg', '.jpeg', '.webp'}
TAMANHO_MAXIMO_BYTES = 10 * 1024 * 1024


def _obter_cliente_s3():
    return boto3.client('s3', region_name=os.getenv('AWS_REGION', 'us-east-2'))


def _obter_bucket_docs() -> str:
    bucket = os.getenv('S3_BUCKET_DOCS', '').strip()
    if not bucket:
        raise ValueError('Variável S3_BUCKET_DOCS não configurada.')
    return bucket


def _normalizar_nome_kit(codigo_kit: str) -> str:
    return re.sub(r'\s+', '', (codigo_kit or '').strip())


def _normalizar_codigo_edital(codigo_edital: str) -> str:
    return re.sub(r'[^A-Za-z0-9_-]', '_', (codigo_edital or 'PADRAO').strip())


def otimizar_imagem_para_webp(
    file_bytes: bytes,
    nome_original: str,
    mime_type: str,
    max_lado: int = 1600,
    qualidade: int = 82,
) -> tuple[bytes, str, str]:
    """
    Converte imagens (PNG/JPG/JPEG/WEBP) para WebP otimizado.
    Se for PDF ou falhar a leitura como imagem, retorna os bytes originais.
    """
    ext = nome_original.rsplit('.', 1)[-1].lower() if '.' in (nome_original or '') else ''
    if ext == 'pdf' or (mime_type or '').lower() == 'application/pdf':
        return file_bytes, 'pdf', 'application/pdf'

    if ext not in {'png', 'jpg', 'jpeg', 'webp'}:
        return file_bytes, (ext or 'bin'), (mime_type or 'application/octet-stream')

    try:
        with Image.open(BytesIO(file_bytes)) as img:
            # Corrige fotos tiradas na vertical no celular
            img = ImageOps.exif_transpose(img)

            # Preserva transparência apenas se existir (útil para fotos de mochilas)
            if img.mode in ('RGBA', 'LA'):
                pass
            elif img.mode == 'P':
                img = img.convert('RGBA')
            elif img.mode != 'RGB':
                img = img.convert('RGB')

            # Redimensiona mantendo proporção apenas se ultrapassar o limite
            if max(img.size) > max_lado:
                img.thumbnail((max_lado, max_lado), Image.Resampling.LANCZOS)

            saida = BytesIO()
            img.save(saida, format='WEBP', quality=qualidade, method=6)
            return saida.getvalue(), 'webp', 'image/webp'
    except Exception:
        # Fallback seguro: nunca bloqueia o upload se o Pillow não conseguir converter
        return file_bytes, (ext or 'bin'), (mime_type or 'application/octet-stream')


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
    file_bytes, extensao, content_type = otimizar_imagem_para_webp(
        file_bytes,
        nome_original,
        mime_type,
        max_lado=1600,
        qualidade=82,
    )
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
            ContentType=content_type,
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


def upload_imagem_kit(file_bytes: bytes, nome_original: str, mime_type: str, codigo_edital: str, codigo_kit: str) -> str | None:
    file_bytes, ext_final, content_type = otimizar_imagem_para_webp(
        file_bytes,
        nome_original,
        mime_type,
        max_lado=900,
        qualidade=80,
    )
    ext = f'.{ext_final}'
    if ext not in EXTENSOES_IMAGEM_KIT:
        ext = '.png'
        content_type = mime_type or 'image/png'

    edital_limpo = _normalizar_codigo_edital(codigo_edital)
    kit_limpo = _normalizar_nome_kit(codigo_kit)
    prefixo = f'kits/{edital_limpo}/{kit_limpo}'
    chave_s3 = f'{prefixo}{ext}'

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()

        for old_ext in EXTENSOES_IMAGEM_KIT:
            old_key = f'{prefixo}{old_ext}'
            if old_key != chave_s3:
                try:
                    cliente.delete_object(Bucket=bucket, Key=old_key)
                except (ClientError, NoCredentialsError):
                    pass

        cliente.put_object(
            Bucket=bucket,
            Key=chave_s3,
            Body=file_bytes,
            ContentType=content_type,
        )
        return chave_s3
    except (ClientError, NoCredentialsError, ValueError) as e:
        print(f'Erro ao subir imagem do kit no S3: {e}')
        return None


def listar_urls_imagens_kits(codigo_edital: str, expires_in: int = 3600) -> dict:
    edital_limpo = _normalizar_codigo_edital(codigo_edital)
    prefixo = f'kits/{edital_limpo}/'

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        resp = cliente.list_objects_v2(Bucket=bucket, Prefix=prefixo)
        mapa = {}
        for obj in resp.get('Contents', []):
            chave = obj['Key']
            arquivo = os.path.basename(chave)
            nome_sem_ext = os.path.splitext(arquivo)[0]
            mapa[nome_sem_ext] = cliente.generate_presigned_url(
                'get_object',
                Params={'Bucket': bucket, 'Key': chave},
                ExpiresIn=expires_in,
            )
        return mapa
    except (ClientError, NoCredentialsError, ValueError) as e:
        print(f'Erro ao listar imagens de kits no S3: {e}')
        return {}


def _chave_catalogo_edital(codigo_edital: str) -> str:
    edital_limpo = _normalizar_codigo_edital(codigo_edital)
    return f'kits/{edital_limpo}/_catalogo.json'


def carregar_catalogo_edital(codigo_edital: str, catalogo_padrao: dict) -> dict:
    chave = _chave_catalogo_edital(codigo_edital)
    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        resp = cliente.get_object(Bucket=bucket, Key=chave)
        conteudo = json.loads(resp['Body'].read().decode('utf-8'))
        if isinstance(conteudo, dict) and conteudo:
            return conteudo
    except (ClientError, NoCredentialsError, ValueError, json.JSONDecodeError):
        pass
    return {k: list(v) for k, v in catalogo_padrao.items()}


def salvar_catalogo_edital(codigo_edital: str, catalogo: dict) -> bool:
    chave = _chave_catalogo_edital(codigo_edital)
    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        cliente.put_object(
            Bucket=bucket,
            Key=chave,
            Body=json.dumps(catalogo, ensure_ascii=False, indent=2).encode('utf-8'),
            ContentType='application/json; charset=utf-8',
        )
        return True
    except (ClientError, NoCredentialsError, ValueError) as e:
        print(f'Erro ao salvar catálogo do edital no S3: {e}')
        return False


def renomear_imagem_kit(codigo_edital: str, nome_antigo: str, nome_novo: str) -> bool:
    edital_limpo = _normalizar_codigo_edital(codigo_edital)
    antigo_limpo = _normalizar_nome_kit(nome_antigo)
    novo_limpo = _normalizar_nome_kit(nome_novo)

    if antigo_limpo == novo_limpo:
        return True

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        prefixo_antigo = f'kits/{edital_limpo}/{antigo_limpo}'

        for ext in EXTENSOES_IMAGEM_KIT:
            chave_antiga = f'{prefixo_antigo}{ext}'
            try:
                cliente.head_object(Bucket=bucket, Key=chave_antiga)
                chave_nova = f'kits/{edital_limpo}/{novo_limpo}{ext}'
                cliente.copy_object(
                    Bucket=bucket,
                    CopySource={'Bucket': bucket, 'Key': chave_antiga},
                    Key=chave_nova,
                )
                cliente.delete_object(Bucket=bucket, Key=chave_antiga)
                return True
            except ClientError:
                continue
        return False
    except (ClientError, NoCredentialsError, ValueError) as e:
        print(f'Erro ao renomear imagem no S3: {e}')
        return False


def excluir_imagem_kit(codigo_edital: str, codigo_kit: str) -> None:
    edital_limpo = _normalizar_codigo_edital(codigo_edital)
    kit_limpo = _normalizar_nome_kit(codigo_kit)
    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        for ext in EXTENSOES_IMAGEM_KIT:
            try:
                cliente.delete_object(Bucket=bucket, Key=f'kits/{edital_limpo}/{kit_limpo}{ext}')
            except ClientError:
                pass
    except (ClientError, NoCredentialsError, ValueError):
        pass   

def baixar_documento_privado(chave_s3: str) -> tuple[bytes | None, str]:
    chave = str(chave_s3 or '').strip()
    if not chave:
        return None, 'application/octet-stream'

    try:
        bucket = _obter_bucket_docs()
        cliente = _obter_cliente_s3()
        resp = cliente.get_object(Bucket=bucket, Key=chave)
        conteudo = resp['Body'].read()
        content_type = resp.get('ContentType') or 'application/octet-stream'
        return conteudo, content_type
    except (ClientError, NoCredentialsError, ValueError):
        return None, 'application/octet-stream'    