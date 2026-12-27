import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash, generate_password_hash

from app.models import ValidacaoOtpInscricao, db
from app.services.email_service import enviar_email_detalhado

logger = logging.getLogger(__name__)

OTP_EXPIRACAO_MINUTOS = 15
OTP_MAX_TENTATIVAS = 5
OTP_BLOQUEIO_MINUTOS = 5
OTP_COOLDOWN_REENVIO_SEGUNDOS = 60


def _agora_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _sms_ativo() -> bool:
    return os.getenv('SMS_OTP_ATIVO', 'false').strip().lower() in {'1', 'true', 'yes', 'sim', 'on'}


def mascarar_email(email: str) -> str:
    email_limpo = (email or '').strip()
    if '@' not in email_limpo:
        return email_limpo
    usuario, dominio = email_limpo.split('@', 1)
    if len(usuario) <= 2:
        prefixo = usuario[:1] + '*'
    else:
        prefixo = usuario[:2] + ('*' * min(4, len(usuario) - 2))
    return f'{prefixo}@{dominio}'


def mascarar_telefone(telefone: str) -> str:
    digitos = re.sub(r'\D', '', telefone or '')
    if len(digitos) < 4:
        return ''
    final = digitos[-4:]
    if len(digitos) >= 10:
        ddd = digitos[:2]
        return f'({ddd}) *****-{final}'
    return f'****-{final}'


def _gerar_codigo_4_digitos() -> str:
    return f'{secrets.randbelow(9000) + 1000:04d}'


def _enviar_email_otp(email_destino: str, nome: str, codigo_otp: str, link_ativacao: str) -> tuple[bool, str]:
    primeiro_nome = (nome or 'Colaborador').strip().split()[0]
    assunto = f'Código de ativação: {codigo_otp} — Kit Escolar Funfarme'

    base_link = (link_ativacao or '/inscricao/ativar').strip()
    separador = '&' if '?' in base_link else '?'
    link_com_codigo = f'{base_link}{separador}codigo={codigo_otp}'

    corpo_texto = (
        f'Olá, {primeiro_nome}!\n\n'
        f'Seu código de ativação para o Portal de Inscrição do Kit Escolar Funfarme é:\n'
        f'{codigo_otp}\n\n'
        f'Ele expira em {OTP_EXPIRACAO_MINUTOS} minutos.\n'
        f'Acesse já com o código preenchido: {link_com_codigo}\n'
    )

    html = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f1f5f9;padding:24px;color:#0f172a;">
        <div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #cbd5e1;border-radius:16px;overflow:hidden;">
            <div style="background:linear-gradient(135deg,#003a70 0%,#00569e 65%,#0284c7 100%);padding:20px 24px;color:#ffffff;">
                <div style="font-size:12px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;opacity:0.9;">
                    Funfarme • Kit Escolar
                </div>
                <h2 style="margin:4px 0 0 0;font-size:20px;font-weight:800;">Código de Ativação</h2>
            </div>
            <div style="padding:24px;">
                <p style="margin:0 0 14px 0;font-size:15px;color:#334155;">
                    Olá, <strong>{primeiro_nome}</strong>! Use o código abaixo para confirmar seu acesso e continuar a inscrição:
                </p>
                <div style="text-align:center;margin:20px 0;padding:18px 12px;background:#f0f9ff;border:2px dashed #0284c7;border-radius:12px;">
                    <span style="display:inline-block;font-family:'Courier New',monospace;font-size:36px;font-weight:800;letter-spacing:14px;padding-left:14px;color:#003a70;user-select:all;-webkit-user-select:all;">{codigo_otp}</span>
                </div>
                <p style="margin:0 0 20px 0;font-size:13px;color:#64748b;text-align:center;">
                    Válido por <strong>{OTP_EXPIRACAO_MINUTOS} minutos</strong>. Dê um duplo clique (ou toque e segure) no código acima para copiar.
                </p>
                <div style="text-align:center;">
                    <a href="{link_com_codigo}" style="display:inline-block;background:#00569e;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 24px;border-radius:10px;font-size:14px;">
                        Abrir Tela de Ativação
                    </a>
                </div>
            </div>
        </div>
    </div>
    """
    return enviar_email_detalhado(
        destinatarios=email_destino,
        assunto=assunto,
        corpo=corpo_texto,
        html_body=html,
    )


def enviar_sms_otp(telefone: str, codigo_otp: str, nome: str) -> tuple[bool, str]:
    """
    Adaptador plugável para envio de SMS OTP.
    Enquanto SMS_OTP_ATIVO for false (padrão), não bloqueia o fluxo.
    Quando o SMS estiver ativo na AWS (SNS), implemente o envio E.164 aqui.
    """
    if not _sms_ativo():
        return False, 'SMS inativo na AWS (SMS_OTP_ATIVO=false).'

    digitos = re.sub(r'\D', '', telefone or '')
    if not digitos:
        return False, 'Telefone não informado.'

    # Stub pronto para AWS SNS:
    # e164 = digitos if digitos.startswith('55') else f'55{digitos}'
    # sns = boto3.client('sns', region_name=os.getenv('AWS_REGION', 'us-east-2'))
    # sns.publish(PhoneNumber=f'+{e164}', Message=f'Kit Escolar Funfarme: seu codigo e {codigo_otp}.')
    logger.info('SMS_OTP_ATIVO=true, mas cliente SNS ainda não configurado para %s.', mascarar_telefone(telefone))
    return False, 'Provedor SMS ainda não configurado.'


def gerar_e_enviar_otp(
    cracha: int,
    nome: str,
    email: str,
    telefone: str = '',
    link_ativacao: str = '',
    forcar_reenvio: bool = False,
) -> tuple[bool, str, dict]:
    email_limpo = (email or '').strip().lower()
    telefone_limpo = (telefone or '').strip()
    agora = _agora_utc_naive()

    registro = (
        ValidacaoOtpInscricao.query
        .filter_by(cracha=int(cracha))
        .order_by(ValidacaoOtpInscricao.id.desc())
        .first()
    )

    if registro and registro.bloqueio_ate and agora < registro.bloqueio_ate:
        segundos_rest = int((registro.bloqueio_ate - agora).total_seconds())
        minutos_rest = max(1, (segundos_rest + 59) // 60)
        return False, f'Muitas tentativas incorretas. Aguarde {minutos_rest} minuto(s) para tentar novamente.', {
            'bloqueado': True,
            'segundos_restantes': segundos_rest,
        }

    if forcar_reenvio and registro and registro.ultimo_envio_em:
        decorrido = (agora - registro.ultimo_envio_em).total_seconds()
        if decorrido < OTP_COOLDOWN_REENVIO_SEGUNDOS:
            restante = int(OTP_COOLDOWN_REENVIO_SEGUNDOS - decorrido)
            return False, f'Aguarde {restante}s para reenviar o código.', {
                'cooldown_segundos': restante,
            }

    codigo_otp = _gerar_codigo_4_digitos()
    codigo_hash = generate_password_hash(codigo_otp)
    expira_em = agora + timedelta(minutes=OTP_EXPIRACAO_MINUTOS)

    sms_ok, _ = enviar_sms_otp(telefone_limpo, codigo_otp, nome)
    canal = 'EMAIL_SMS' if sms_ok else 'EMAIL'

    email_ok, email_erro = _enviar_email_otp(
        email_destino=email_limpo,
        nome=nome,
        codigo_otp=codigo_otp,
        link_ativacao=link_ativacao or '/inscricao/ativar',
    )

    if not email_ok and not sms_ok:
        logger.error('Falha ao enviar OTP por e-mail para crachá %s: %s', cracha, email_erro)
        return False, f'Não foi possível enviar o código por e-mail: {email_erro}', {
            'canal': canal,
            'sms_ativo': _sms_ativo(),
        }

    if not registro:
        registro = ValidacaoOtpInscricao(cracha=int(cracha))
        db.session.add(registro)

    registro.email_destino = email_limpo
    registro.telefone_destino = telefone_limpo or None
    registro.codigo_hash = codigo_hash
    registro.canal_envio = canal
    registro.verificado = False
    registro.tentativas_erradas = 0
    registro.bloqueio_ate = None
    registro.expira_em = expira_em
    registro.ultimo_envio_em = agora
    db.session.commit()

    return True, 'Código de ativação enviado com sucesso.', {
        'canal': canal,
        'sms_ativo': _sms_ativo(),
        'email_mascarado': mascarar_email(email_limpo),
        'telefone_mascarado': mascarar_telefone(telefone_limpo),
        'expira_em': expira_em.isoformat(),
        'cooldown_segundos': OTP_COOLDOWN_REENVIO_SEGUNDOS,
    }


def validar_otp(cracha: int, codigo_digitado: str) -> tuple[bool, str, dict]:
    codigo_limpo = re.sub(r'\D', '', codigo_digitado or '')
    if len(codigo_limpo) != 4:
        return False, 'Informe o código de 4 dígitos.', {}

    agora = _agora_utc_naive()
    registro = (
        ValidacaoOtpInscricao.query
        .filter_by(cracha=int(cracha))
        .order_by(ValidacaoOtpInscricao.id.desc())
        .first()
    )

    if not registro:
        return False, 'Código de ativação não encontrado. Faça a identificação novamente.', {}

    # Bloqueia reuso de código já utilizado
    if registro.verificado:
        return False, 'Este código já foi utilizado. Se precisar continuar, retorne ao portal ou solicite um novo código.', {
            'ja_utilizado': True,
        }

    if registro.bloqueio_ate and agora < registro.bloqueio_ate:
        segundos_rest = int((registro.bloqueio_ate - agora).total_seconds())
        minutos_rest = max(1, (segundos_rest + 59) // 60)
        return False, f'Acesso temporariamente bloqueado. Aguarde {minutos_rest} minuto(s).', {
            'bloqueado': True,
            'segundos_restantes': segundos_rest,
        }

    if registro.expira_em and agora > registro.expira_em:
        return False, 'O código expirou. Clique em Reenviar para gerar um novo.', {
            'expirado': True,
        }

    if not check_password_hash(registro.codigo_hash, codigo_limpo):
        registro.tentativas_erradas = (registro.tentativas_erradas or 0) + 1
        restantes = OTP_MAX_TENTATIVAS - registro.tentativas_erradas

        if registro.tentativas_erradas >= OTP_MAX_TENTATIVAS:
            registro.bloqueio_ate = agora + timedelta(minutes=OTP_BLOQUEIO_MINUTOS)
            registro.tentativas_erradas = 0
            db.session.commit()
            return False, f'Limite de tentativas excedido. Bloqueado por {OTP_BLOQUEIO_MINUTOS} minutos.', {
                'bloqueado': True,
            }

        db.session.commit()
        return False, f'Código incorreto. Restam {restantes} tentativa(s).', {
            'tentativas_restantes': restantes,
        }

    # Uso único: marca como verificado e invalida o hash/expiração imediatamente
    registro.verificado = True
    registro.codigo_hash = generate_password_hash(secrets.token_hex(16))
    registro.expira_em = agora
    registro.tentativas_erradas = 0
    registro.bloqueio_ate = None
    db.session.commit()

    return True, 'Código confirmado com sucesso!', {
        'email_destino': registro.email_destino,
        'telefone_destino': registro.telefone_destino or '',
    }


def obter_status_otp(cracha: int) -> dict:
    agora = _agora_utc_naive()
    registro = (
        ValidacaoOtpInscricao.query
        .filter_by(cracha=int(cracha))
        .order_by(ValidacaoOtpInscricao.id.desc())
        .first()
    )

    if not registro:
        return {
            'existe': False,
            'sms_ativo': _sms_ativo(),
            'cooldown_segundos': 0,
            'segundos_restantes_expiracao': 0,
        }

    cooldown = 0
    if registro.ultimo_envio_em:
        decorrido = (agora - registro.ultimo_envio_em).total_seconds()
        if decorrido < OTP_COOLDOWN_REENVIO_SEGUNDOS:
            cooldown = int(OTP_COOLDOWN_REENVIO_SEGUNDOS - decorrido)

    exp_seg = 0
    if registro.expira_em and agora < registro.expira_em:
        exp_seg = int((registro.expira_em - agora).total_seconds())

    bloqueado = bool(registro.bloqueio_ate and agora < registro.bloqueio_ate)

    return {
        'existe': True,
        'verificado': bool(registro.verificado),
        'canal_envio': registro.canal_envio,
        'sms_ativo': _sms_ativo(),
        'email_mascarado': mascarar_email(registro.email_destino),
        'telefone_mascarado': mascarar_telefone(registro.telefone_destino or ''),
        'cooldown_segundos': cooldown,
        'segundos_restantes_expiracao': exp_seg,
        'bloqueado': bloqueado,
    }