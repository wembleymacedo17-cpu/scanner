from io import BytesIO
import re
import qrcode

from app.models import RetiradaDependente, RetiradaJovemAprendiz


def normalizar_cpf(cpf: str) -> str:
    digitos = re.sub(r'\D', '', str(cpf or ''))
    if not digitos or len(digitos) != 11:
        return ''
    return digitos


def normalizar_cracha(cracha: str | int) -> int | None:
    digitos = re.sub(r'\D', '', str(cracha or ''))
    if not digitos:
        return None
    return int(digitos)


def montar_payload_qrcode(codigo_retirada: str) -> str:
    codigo = str(codigo_retirada or '').strip()
    if codigo.startswith('RETIRADA_KIT:'):
        codigo = codigo.replace('RETIRADA_KIT:', '', 1).strip()
    if not codigo:
        raise ValueError('codigo_retirada vazio.')
    return f'RETIRADA_KIT:{codigo}'


def gerar_qrcode_bytes(codigo_retirada: str) -> BytesIO:
    payload = montar_payload_qrcode(codigo_retirada)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4
    )
    qr.add_data(payload)
    qr.make(fit=True)

    imagem = qr.make_image(fill_color='black', back_color='white')
    buffer = BytesIO()
    imagem.save(buffer, format='PNG')
    buffer.seek(0)
    return buffer


def formatar_itens_resumo(resumo_kits: str) -> list[str]:
    if not resumo_kits:
        return []
    return [parte.strip() for parte in str(resumo_kits).split('|') if parte.strip()]


def consultar_retirada_por_cracha_e_cpf(cracha: str | int, cpf: str) -> dict | None:
    cracha_int = normalizar_cracha(cracha)
    cpf_limpo = normalizar_cpf(cpf)

    if cracha_int is None or not cpf_limpo:
        return None

    registro = (
        RetiradaDependente.query
        .filter_by(id_colaborador=cracha_int, cpf=cpf_limpo)
        .first()
    )
    if not registro:
        registro = (
            RetiradaJovemAprendiz.query
            .filter_by(id_colaborador=cracha_int, cpf=cpf_limpo)
            .first()
        )

    if not registro:
        return None

    dados = registro.to_dict()
    return {
        'codigo_retirada': dados['codigo_retirada'],
        'id_colaborador': dados['id_colaborador'],
        'nome_colaborador': dados['nome_colaborador'],
        'tipo_publico': dados['tipo_publico'],
        'qtd_kits': dados['qtd_kits'],
        'status': dados['status'],
        'resumo_kits': dados['resumo_kits'],
        'itens': formatar_itens_resumo(dados['resumo_kits'])
    }


def buscar_retirada_por_codigo(codigo_retirada: str) -> dict | None:
    codigo = str(codigo_retirada or '').strip()
    if codigo.startswith('RETIRADA_KIT:'):
        codigo = codigo.replace('RETIRADA_KIT:', '', 1).strip()
    if not codigo:
        return None

    registro = RetiradaDependente.query.filter_by(codigo_retirada=codigo).first()
    if not registro:
        registro = RetiradaJovemAprendiz.query.filter_by(codigo_retirada=codigo).first()

    if not registro:
        return None

    return registro.to_dict()