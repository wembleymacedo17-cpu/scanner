import json
import logging
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

MODELOS_GEMINI_FALLBACK_FIXOS = [
    'gemini-3.1-flash-lite',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
]

# ==================== CONFIGURAÇÃO DE MODELOS ====================

MODELOS_GEMINI_PADRAO = [
    m.strip()
    for m in os.getenv('GEMINI_MODELOS', 'gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.5-flash-lite').split(',')
    if m.strip()
]

ERROS_RETRY = (
    '429',
    '503',
    'unavailable',
    'high demand',
    'overloaded',
    'timeout',
    'deadline',
    'resource_exhausted',
    'rate limit',
)

_cliente_gemini = None


def _obter_cliente_gemini() -> genai.Client:
    global _cliente_gemini
    if _cliente_gemini is None:
        api_key = os.getenv('GEMINI_API_KEY', '').strip()
        if not api_key:
            raise RuntimeError('GEMINI_API_KEY não configurada no ambiente (.env).')
        _cliente_gemini = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=35_000),
        )
    return _cliente_gemini  

def obter_modelos_gemini_ativos() -> list[str]:
    try:
        from app.models.inscricao_models import ConfiguracaoModeloIA

        cfg = ConfiguracaoModeloIA.query.filter_by(id=1).first()
        if cfg and isinstance(cfg.modelos_ordem, list):
            limpos = [str(m).strip() for m in cfg.modelos_ordem if str(m).strip()]
            if limpos:
                return limpos
    except Exception:
        pass
    return list(MODELOS_GEMINI_PADRAO or MODELOS_GEMINI_FALLBACK_FIXOS)


def _registrar_telemetria_ia(
    modelo: str,
    titulo_doc: str,
    status: str,
    latencia_ms: int,
    tentativa: int = 1,
    eh_fallback: bool = False,
    erro_resumo: str | None = None,
) -> None:
    try:
        from app.models.models import db
        from app.models.inscricao_models import LogTelemetriaIA

        registro = LogTelemetriaIA(
            modelo=(modelo or '')[:80],
            titulo_doc=(titulo_doc or 'documento')[:80],
            status=(status or 'ERRO')[:20],
            latencia_ms=max(0, int(latencia_ms or 0)),
            tentativa=max(1, int(tentativa or 1)),
            eh_fallback=bool(eh_fallback),
            erro_resumo=(str(erro_resumo)[:250] if erro_resumo else None),
            criado_em=datetime.now(timezone.utc),
        )
        db.session.add(registro)
        db.session.commit()
    except Exception:
        try:
            from app.models.models import db
            db.session.rollback()
        except Exception:
            pass


def testar_modelos_ia_ao_vivo(modelos: list[str] | None = None) -> list[dict]:
    client = _obter_cliente_gemini()
    lista = modelos or obter_modelos_gemini_ativos()
    resultados = []

    for modelo in lista:
        inicio = time.monotonic()
        try:
            resp = client.models.generate_content(
                model=modelo,
                contents=['Responda apenas: OK'],
                config=types.GenerateContentConfig(temperature=0),
            )
            latencia_ms = int((time.monotonic() - inicio) * 1000)
            texto = (resp.text or '').strip()[:40]
            _registrar_telemetria_ia(modelo, 'Teste Ao Vivo', 'SUCESSO', latencia_ms, 1, False)
            resultados.append({
                'modelo': modelo,
                'ok': True,
                'latencia_ms': latencia_ms,
                'resposta': texto or 'OK',
                'erro': None,
            })
        except Exception as exc:
            latencia_ms = int((time.monotonic() - inicio) * 1000)
            erro_str = str(exc)[:180]
            _registrar_telemetria_ia(modelo, 'Teste Ao Vivo', 'ERRO', latencia_ms, 1, False, erro_str)
            resultados.append({
                'modelo': modelo,
                'ok': False,
                'latencia_ms': latencia_ms,
                'resposta': None,
                'erro': erro_str,
            })

    return resultados

def _anos_escolares_aceitos(ciclo_ano: int | None = None, ano_escolar_referencia: int | None = None) -> set[int]:
    """
    Calcula dinamicamente os anos letivos aceitos para comprovantes escolares.
    """
    hoje = date.today()
    anos = {hoje.year, hoje.year + 1}
    if ciclo_ano:
        anos.add(int(ciclo_ano))
    if ano_escolar_referencia:
        anos.add(int(ano_escolar_referencia))
        anos.add(int(ano_escolar_referencia) - 1)
    return anos


# ==================== 8 SCHEMAS JSON (GEMINI) ====================

generation_config_certidao = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um assistente especializado em extração de dados. Sua tarefa é analisar o(s) documento(s) fornecido(s) '
        '(pode ser 1 imagem/PDF completo ou 2 imagens: frente e verso do RG/CIN).\n'
        "Regra 1: Verifique se o documento é uma Certidão de Nascimento OU um RG / CIN (Carteira de Identidade Nacional) válido. "
        "Se for, classifique 'documento_valido' como true. Se for qualquer outro tipo de documento (CNH, carteirinha, boleto, "
        'foto de pessoa, meme, objeto, paisagem) ou estiver ilegível, classifique como false.\n'
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "e direta o que aparece na imagem (ex: 'uma foto de pessoa', 'uma CNH', 'um boleto de luz', 'um meme'). "
        "Se 'documento_valido' for true, retorne null.\n"
        "Regra 3: Verifique se o documento está totalmente legível. Se estiver borrado, muito escuro, cortado ou ilegível "
        "a ponto de não conseguir ler os dados com segurança, classifique 'legivel' como false. Caso contrário, true.\n"
        "Regra 4: Classifique 'lado_detectado': 'frente' (apenas foto/número sem filiação), 'verso' (apenas filiação/nascimento sem foto) "
        "ou 'completo' (Certidão completa, PDF completo ou frente e verso enviados juntos).\n"
        "Regra 5: Informe em 'possui_filiacao' (boolean) se há pelo menos um nome de pai ou mãe visível. "
        'Lembre-se: no RG antigo e na nova CIN, a filiação e a data de nascimento ficam no verso.\n'
        "Regra 6: Extraia o nome completo do pai ('nome_pai') e o nome completo da mãe ('nome_mae'), exatamente como constam no documento "
        '(no RG/CIN, procure por filiação). Se um dos nomes não existir (ex: pai ausente) ou esse lado não estiver visível, retorne null.\n'
        "Regra 7: Extraia o nome completo da criança/titular registrado no documento ('nome_crianca').\n"
        "Regra 8: Extraia a data de nascimento da criança/titular no formato DD/MM/AAAA ('data_nascimento_crianca'). "
        'ATENÇÃO À LEITURA DE DATAS (OCR): Inspecione minuciosamente a imagem antes de extrair a data. '
        'Cuidado com ranhuras, fundo de segurança do papel ou marcas de carimbo sobre os números que possam fazer '
        "a visão computacional confundir dígitos parecidos (ex: '1' com '7', '3' com '8', '0' com '6', ou '5' com '6').\n"
        "Regra 9: Identifique o sexo da criança/titular conforme consta no documento ('sexo_crianca'). "
        "Retorne EXATAMENTE 'Masculino', 'Feminino' ou 'Nao_Identificado' (use 'Nao_Identificado' apenas se não constar no documento "
        'e não for possível identificar com segurança).\n'
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'legivel': {'type': 'BOOLEAN'},
            'lado_detectado': {
                'type': 'STRING',
                'enum': ['frente', 'verso', 'completo'],
            },
            'possui_filiacao': {'type': 'BOOLEAN'},
            'nome_pai': {'type': 'STRING', 'nullable': True},
            'nome_mae': {'type': 'STRING', 'nullable': True},
            'nome_crianca': {'type': 'STRING'},
            'data_nascimento_crianca': {'type': 'STRING'},
            'sexo_crianca': {
                'type': 'STRING',
                'enum': ['Masculino', 'Feminino', 'Nao_Identificado'],
            },
        },
        'required': [
            'documento_valido',
            'legivel',
            'lado_detectado',
            'possui_filiacao',
            'nome_crianca',
            'data_nascimento_crianca',
            'sexo_crianca',
        ],
    },
)

generation_config_declaracao_escolar = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um auditor sênior de documentos acadêmicos e escolares brasileiros.\n'
        'Sua função é analisar o arquivo fornecido, determinar o tipo de documento educacional, '
        'extrair os dados do aluno, o ano letivo / data de emissão e categorizar sua autenticidade.\n\n'
        '1. Tipos de Comprovantes Aceitos (tipo_documento):\n'
        "   - 'Declaracao_Matricula': Declaração, atestado de matrícula ou comprovante de frequência escolar.\n"
        "   - 'Boletim_Escolar': Boletim de notas/frequência oficial.\n"
        "   - 'Comprovante_RA': Carteirinha de estudante, ficha cadastral de RA (Registro do Aluno) ou print de portal escolar com dados do aluno.\n"
        "   - 'Boleto_Mensalidade': Boleto ou carnê escolar/faculdade. ATENÇÃO: O nome no campo 'Pagador' geralmente é o do responsável. "
        'É OBRIGATÓRIO que o NOME DO ALUNO/DEPENDENTE conste no corpo do documento, demonstrativo ou observações.\n'
        "   - 'Outro_Invalido': Documento não acadêmico, boleto genérico sem nome do aluno, comprovante de pagamento avulso sem identificação, foto aleatória ou documento ilegível.\n\n"
        '2. Identificação da Escola (tem_identificacao_escola):\n'
        '   - Retorne true quando houver qualquer indicação de vínculo escolar/acadêmico: nome da escola/faculdade, portal escolar, '
        'RA, boleto escolar, cabeçalho institucional, logotipo, CNPJ, prefeitura/estado ou demonstrativo educacional.\n'
        '   - Retorne false apenas quando o arquivo for totalmente genérico e não demonstrar vínculo escolar/acadêmico.\n\n'
        '3. Análise de Autenticidade (tipo_autenticidade):\n'
        '   - Preencha o campo para fins de auditoria, mas NÃO rejeite documentos aceitos apenas por ausência de assinatura, carimbo, QR Code ou validador.\n'
        "   - 'Fisica': possui assinatura manual, rubrica ou carimbo.\n"
        "   - 'Digital': possui QR Code, chave/link de validação, Gov.br, ICP-Brasil ou assinatura eletrônica.\n"
        "   - 'Sistema_Sem_Validador': documento de portal/sistema escolar, boletim, RA, ficha escolar ou boleto escolar sem validador público.\n"
        "   - 'Nenhuma': use somente quando o arquivo não demonstrar vínculo escolar/acadêmico.\n\n"
        '4. Regra de Validade (eh_declaracao_matricula):\n'
        "   - Retorne true se 'tipo_documento' for 'Declaracao_Matricula', 'Boletim_Escolar', 'Comprovante_RA' ou 'Boleto_Mensalidade' "
        'e houver nome do aluno/dependente no documento.\n'
        "   - Retorne false se o tipo for 'Outro_Invalido' ou se não for possível identificar o nome do aluno/dependente.\n\n"
        '5. Extração de Dados, Ano Letivo, Data e Tolerância OCR:\n'
        "   - 'nome_aluno': Nome completo do aluno/dependente. Em boletos, procure obrigatoriamente no demonstrativo, observações ou campo 'Aluno/Beneficiário'. "
        'Se o nome contiver pequenas variações, faltar nomes do meio ou tiver caracteres abreviados, extraia conforme impresso.\n'
        "   - 'ano_letivo_detectado': Ano letivo/escolar (inteiro de 4 dígitos, ex: 2026 ou 2027) citado no documento. Se não constar, retorne null.\n"
        "   - 'data_emissao': Data de emissão ou vencimento do comprovante no formato DD/MM/AAAA (se constar). Caso contrário, retorne null.\n"
        "   - 'codigo_validacao': Chave, código de validação, hash ou URL do validador (se houver, caso contrário null).\n"
        '   - TOLERÂNCIA A RUÍDOS E MANCHAS (OCR): Cuidado com sombras, dobras, marcas de scanner ou rasuras sobre nomes e datas. '
        "Dígitos parecidos podem ser confundidos (ex: '1' com '7', '3' com '8', '0' com '6'). Faça uma inspeção minuciosa.\n\n"
        '6. Descrição de Conteúdo Incompatível e Motivo de Rejeição:\n'
        "   - 'descricao_conteudo_invalido': Caso NÃO seja um documento escolar aceito, descreva sucintamente em português o que aparece na imagem "
        "(ex: 'um comprovante de PIX', 'uma CNH', 'uma foto de pessoa', 'um boleto de luz'). Se aceito, retorne null.\n"
        "   - 'motivo_rejeicao': Caso inválido ou incompatível, forneça uma explicação clara (ex: 'Boleto bancário sem o nome do aluno no demonstrativo').\n\n"
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'legivel': {'type': 'BOOLEAN'},
            'eh_declaracao_matricula': {'type': 'BOOLEAN'},
            'tipo_documento': {
                'type': 'STRING',
                'enum': [
                    'Declaracao_Matricula',
                    'Boletim_Escolar',
                    'Comprovante_RA',
                    'Boleto_Mensalidade',
                    'Outro_Invalido',
                ],
            },
            'tem_identificacao_escola': {'type': 'BOOLEAN'},
            'tipo_autenticidade': {
                'type': 'STRING',
                'enum': ['Fisica', 'Digital', 'Sistema_Sem_Validador', 'Nenhuma'],
            },
            'codigo_validacao': {'type': 'STRING', 'nullable': True},
            'nome_aluno': {'type': 'STRING'},
            'ano_letivo_detectado': {'type': 'INTEGER', 'nullable': True},
            'data_emissao': {'type': 'STRING', 'nullable': True},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'motivo_rejeicao': {'type': 'STRING', 'nullable': True},
        },
        'required': [
            'legivel',
            'eh_declaracao_matricula',
            'tipo_documento',
            'tem_identificacao_escola',
            'tipo_autenticidade',
            'nome_aluno',
        ],
    },
)

generation_config_adocao_averbacao = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um assistente rigoroso de auditoria de documentos civis (Certidão de Nascimento com averbação).\n'
        "Regra 1: Verifique se o documento é uma Certidão de Nascimento válida. Classifique 'documento_valido' como true ou false.\n"
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma foto de pessoa', 'uma CNH', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Verifique se o documento está totalmente legível. Classifique 'legivel' como true ou false.\n"
        "Regra 4: Verifique se existe explicitamente uma averbação, anotação, carimbo ou texto oficial informando a ADOÇÃO no documento. "
        "Classifique 'tem_averbacao_adocao' como true ou false.\n"
        "Regra 5: Extraia o nome completo da criança registrada ('nome_crianca').\n"
        "Regra 6: Extraia a data de nascimento da criança no formato DD/MM/AAAA ('data_nascimento_crianca'). "
        'ATENÇÃO À LEITURA DE DATAS (OCR): Inspecione minuciosamente a imagem antes de extrair. '
        "Cuidado com ranhuras, fundo de segurança do papel ou carimbos que possam confundir dígitos parecidos (ex: '1' com '7', '3' com '8', '0' com '6', ou '5' com '6').\n"
        "Regra 7: Extraia o sexo da criança ('sexo_crianca': 'Masculino', 'Feminino' ou 'Nao_Identificado').\n"
        "Regra 8: Extraia a lista de nomes dos pais atuais (constantes na certidão ou na averbação de adoção) em uma lista de strings chamada 'nomes_pais_responsaveis'.\n"
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'legivel': {'type': 'BOOLEAN'},
            'tem_averbacao_adocao': {'type': 'BOOLEAN'},
            'nome_crianca': {'type': 'STRING'},
            'data_nascimento_crianca': {'type': 'STRING'},
            'sexo_crianca': {'type': 'STRING', 'enum': ['Masculino', 'Feminino', 'Nao_Identificado']},
            'nomes_pais_responsaveis': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        },
        'required': [
            'documento_valido',
            'legivel',
            'tem_averbacao_adocao',
            'nome_crianca',
            'data_nascimento_crianca',
            'sexo_crianca',
            'nomes_pais_responsaveis',
        ],
    },
)

generation_config_guarda_adocao = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um auditor jurídico rigoroso de documentos judiciais (Termo de Guarda, Sentença ou Decisão Judicial para fins de adoção).\n'
        "Regra 1: Verifique se o documento é de origem judicial válida (Termo de Guarda, Sentença, Decisão). Classifique 'documento_judicial_valido' como true ou false.\n"
        "Regra 2: Se 'documento_judicial_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma certidão de nascimento comum', 'uma foto de pessoa', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Verifique se o documento está legível e possui elementos de autenticidade (assinatura do juiz, carimbo oficial ou código de validação digital). "
        "Classifique 'legivel_e_autentico' como true ou false.\n"
        'Regra 4: Verifique se o texto cita explicitamente que a guarda foi concedida para **Fins de Adoção** '
        "(ou estágio de convivência com finalidade adotiva). Classifique 'guarda_para_fins_de_adocao' como true ou false.\n"
        "Regra 5: Extraia o nome completo da criança ou adolescente ('nome_crianca').\n"
        "Regra 6: Extraia a data de nascimento da criança no formato DD/MM/AAAA, se houver ('data_nascimento_crianca'). Se não constar, retorne string vazia. "
        "ATENÇÃO À LEITURA DE DATAS (OCR): Inspecione marcas de carimbos para não confundir dígitos parecidos (ex: '1' com '7', '3' com '8', '0' com '6', '5' com '6').\n"
        "Regra 7: Extraia o nome completo do guardião/responsável legal nomeado no documento ('nome_guardiao').\n"
        "Regra 8: Se o documento mencionar prazo de validade ou data de vencimento da guarda provisória, extraia em 'data_validade' no formato DD/MM/AAAA. Caso contrário, retorne null.\n"
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_judicial_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'legivel_e_autentico': {'type': 'BOOLEAN'},
            'guarda_para_fins_de_adocao': {'type': 'BOOLEAN'},
            'nome_crianca': {'type': 'STRING'},
            'data_nascimento_crianca': {'type': 'STRING'},
            'nome_guardiao': {'type': 'STRING'},
            'data_validade': {'type': 'STRING', 'nullable': True},
        },
        'required': [
            'documento_judicial_valido',
            'legivel_e_autentico',
            'guarda_para_fins_de_adocao',
            'nome_crianca',
            'data_nascimento_crianca',
            'nome_guardiao',
        ],
    },
)

generation_config_uniao_estavel = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um assistente rigoroso de auditoria de documentos civis (Declaração de União Estável).\n'
        "Regra 1: Verifique se o documento é uma Declaração ou Escritura Pública de União Estável válida. Classifique 'documento_valido' como true ou false.\n"
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma certidão de casamento', 'uma foto de pessoa', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Verifique se o documento possui carimbo, selo digital, etiqueta ou menção explícita de 'reconhecimento de firma' em cartório. "
        "Se não houver, classifique 'firma_reconhecida' como false.\n"
        "Regra 4: O reconhecimento de firma pode ser de QUALQUER cartório do Brasil (sem restrição de cidade). Classifique 'cartorio_valido' como true se possuir validação de cartório.\n"
        "Regra 5 (EXTREMA IMPORTÂNCIA): Extraia **APENAS o nome completo** dos dois conviventes/companheiros nos campos 'nome_companheiro_1' e 'nome_companheiro_2'. "
        'NÃO inclua números, RGs, CPFs ou endereços. DICA CRUCIAL: Caso os nomes preenchidos à mão no corpo do texto estejam ilegíveis, '
        'procure obrigatoriamente no carimbo/selo do cartório (geralmente na parte inferior), pois o selo de reconhecimento de firma por semelhança '
        'sempre contém os nomes impressos de forma perfeitamente legível. ATENÇÃO A OCR: Cuidado com ranhuras de carimbos para não alucinar caracteres.\n'
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'firma_reconhecida': {'type': 'BOOLEAN'},
            'cartorio_valido': {'type': 'BOOLEAN'},
            'nome_companheiro_1': {'type': 'STRING'},
            'nome_companheiro_2': {'type': 'STRING'},
        },
        'required': [
            'documento_valido',
            'firma_reconhecida',
            'cartorio_valido',
            'nome_companheiro_1',
            'nome_companheiro_2',
        ],
    },
)

generation_config_doc_complementar = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um assistente especializado em extração de dados de documentos civis brasileiros.\n'
        'Sua tarefa: analisar uma certidão de casamento ou divórcio.\n'
        "Regra 1: Classifique 'documento_valido' como true se for certidão de casamento ou divórcio. Caso contrário, false.\n"
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma certidão de nascimento', 'uma foto de pessoa', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Extraia o nome da pessoa ANTES e DEPOIS da mudança de nome ('nome_antes' e 'nome_depois'). "
        'ATENÇÃO A OCR: Inspecione minuciosamente o documento antes da extração. Cuidado com dobras no papel, selos ou ranhuras '
        'que possam confundir caracteres e números parecidos.\n'
        "Se for divórcio, o nome 'antes' é o nome de casada e 'depois' é o nome retomado. "
        "Se for casamento, o nome 'antes' é o de solteiro(a) e 'depois' é o de casado(a).\n"
        "Regra 4: Extraia também TODOS os nomes completos dos cônjuges identificados na certidão na lista 'nomes_identificados' "
        '(útil para validar vínculo de enteado mesmo quando não houve alteração de sobrenome).\n'
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'tipo_documento': {'type': 'STRING'},
            'nome_antes': {'type': 'STRING', 'nullable': True},
            'nome_depois': {'type': 'STRING', 'nullable': True},
            'nomes_identificados': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        },
        'required': ['documento_valido', 'tipo_documento', 'nomes_identificados'],
    },
)

generation_config_guarda_judicial = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um auditor jurídico rigoroso de Termos ou Certidões de Guarda Judicial.\n'
        "Regra 1: Verifique se o documento é um Termo ou Certidão de Guarda válido. Classifique 'documento_valido' como true ou false.\n"
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma certidão de nascimento', 'uma foto de pessoa', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Verifique se o documento está totalmente legível. Classifique 'legivel' como true ou false.\n"
        "Regra 4: Verifique se o documento possui assinatura do juiz, carimbo oficial ou código de validação digital. Classifique 'autenticidade_judicial' como true ou false.\n"
        "Regra 5: Extraia o nome completo da criança ou adolescente mencionado no documento ('nome_crianca'). "
        'ATENÇÃO A OCR: Faça inspeção minuciosa na leitura de nomes e números, evitando confundir letras similares causados por falhas de impressão ou selos virtuais.\n'
        "Regra 6: Extraia o nome completo do(a) guardião(ã) nomeado(a) no documento ('nome_guardiao').\n"
        "Regra 7: Se o documento mencionar prazo de validade ou data de vencimento da guarda provisória, extraia em 'data_validade' no formato DD/MM/AAAA. Caso contrário, retorne null.\n"
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'legivel': {'type': 'BOOLEAN'},
            'autenticidade_judicial': {'type': 'BOOLEAN'},
            'nome_crianca': {'type': 'STRING'},
            'nome_guardiao': {'type': 'STRING'},
            'data_validade': {'type': 'STRING', 'nullable': True},
        },
        'required': [
            'documento_valido',
            'legivel',
            'autenticidade_judicial',
            'nome_crianca',
            'nome_guardiao',
        ],
    },
)

generation_config_tutela_judicial = types.GenerateContentConfig(
    temperature=0,
    response_mime_type='application/json',
    system_instruction=(
        'Você é um auditor jurídico rigoroso de Termos de Tutela Judicial.\n'
        "Regra 1: Verifique se o documento é um Termo de Tutela válido. Classifique 'documento_valido' como true ou false.\n"
        "Regra 2: Se 'documento_valido' for false, preencha 'descricao_conteudo_invalido' em português descrevendo de forma curta "
        "o que aparece na imagem (ex: 'uma certidão de nascimento', 'uma foto de pessoa', 'um boleto'). Se true, retorne null.\n"
        "Regra 3: Verifique se o documento está totalmente legível. Classifique 'legivel' como true ou false.\n"
        "Regra 4: Verifique se o documento possui assinatura do juiz, carimbo oficial ou código de validação digital. Classifique 'autenticidade_judicial' como true ou false.\n"
        "Regra 5: Extraia o nome completo da criança ou adolescente mencionado no documento ('nome_crianca'). "
        'ATENÇÃO A OCR: Faça inspeção minuciosa na leitura de nomes e números, evitando confundir letras similares causados por falhas de impressão ou selos virtuais.\n'
        "Regra 6: Extraia o nome completo do(a) tutor(a) nomeado(a) no documento ('nome_tutor').\n"
        "Regra 7: Se o documento mencionar prazo de validade ou data de vencimento da tutela provisória, extraia em 'data_validade' no formato DD/MM/AAAA. Caso contrário, retorne null.\n"
        'OBS: NÃO DAR RESPOSTA EXPLICATIVA FORA DO JSON.'
    ),
    response_schema={
        'type': 'OBJECT',
        'properties': {
            'documento_valido': {'type': 'BOOLEAN'},
            'descricao_conteudo_invalido': {'type': 'STRING', 'nullable': True},
            'legivel': {'type': 'BOOLEAN'},
            'autenticidade_judicial': {'type': 'BOOLEAN'},
            'nome_crianca': {'type': 'STRING'},
            'nome_tutor': {'type': 'STRING'},
            'data_validade': {'type': 'STRING', 'nullable': True},
        },
        'required': [
            'documento_valido',
            'legivel',
            'autenticidade_judicial',
            'nome_crianca',
            'nome_tutor',
        ],
    },
)


# ==================== UTILITÁRIOS DE TEXTO, NOMES E DATAS ====================

def padroniza_texto(texto: str) -> str:
    if not texto:
        return ''
    sem_acento = unicodedata.normalize('NFKD', str(texto)).encode('ascii', 'ignore').decode('utf-8')
    limpo = re.sub(r'[^a-zA-Z0-9\s]', ' ', sem_acento)
    return re.sub(r'\s+', ' ', limpo).strip().lower()


def _remover_preposicoes(tokens: list[str]) -> list[str]:
    ignoradas = {'da', 'de', 'do', 'das', 'dos', 'e'}
    return [t for t in tokens if t and t not in ignoradas]


def compara_nomes_flexivel(nome_a: str, nome_b: str) -> bool:
    tokens_a = _remover_preposicoes(padroniza_texto(nome_a).split())
    tokens_b = _remover_preposicoes(padroniza_texto(nome_b).split())
    if not tokens_a or not tokens_b:
        return False
    if tokens_a == tokens_b:
        return True
    if tokens_a[0] != tokens_b[0]:
        return False
    comuns = set(tokens_a) & set(tokens_b)
    menor = min(len(tokens_a), len(tokens_b))
    return len(comuns) >= max(2, menor - 1)


def nomes_correspondem_com_abreviacao(nome_a: str, nome_b: str) -> bool:
    a = padroniza_texto(nome_a).split()
    b = padroniza_texto(nome_b).split()
    if not a or not b:
        return False

    def token_compativel(x: str, y: str) -> bool:
        if x == y:
            return True
        if len(x) == 1:
            return y.startswith(x)
        if len(y) == 1:
            return x.startswith(y)
        return x.startswith(y) or y.startswith(x)

    if not token_compativel(a[0], b[0]) or not token_compativel(a[-1], b[-1]):
        return False

    i = 0
    for token_a in a:
        encontrado = False
        while i < len(b):
            if token_compativel(token_a, b[i]):
                encontrado = True
                i += 1
                break
            i += 1
        if not encontrado:
            return False
    return True


def _parse_data_br(data_str: str | None) -> date | None:
    texto = (data_str or '').strip()
    if not texto:
        return None
    try:
        return datetime.strptime(texto, '%d/%m/%Y').date()
    except ValueError:
        return None


def mensagem_doc_invalido(dados: dict | None, doc_esperado: str) -> str:
    desc = str((dados or {}).get('descricao_conteudo_invalido') or '').strip().rstrip('.')
    if desc:
        return f'Essa imagem parece ser {desc}, e não {doc_esperado}.'
    return f'O arquivo enviado não foi reconhecido como {doc_esperado}.'


def mensagem_erro_tecnico_ia(mensagem: str) -> bool:
    texto = padroniza_texto(str(mensagem or ''))
    termos_tecnicos = (
        'alta demanda',
        'indisponivel',
        'servico de validacao',
        'timeout',
        '429',
        '503',
        'unavailable',
        'tente novamente em alguns instantes',
        'gemini_api_key',
    )
    return any(termo in texto for termo in termos_tecnicos)


# ==================== EXECUÇÃO COM FALLBACK ====================

BACKOFF_PROGRESSIVO = (2, 4, 8)


def _emitir_status(on_status, etapa: str, mensagem: str, **extras) -> None:
    if not callable(on_status):
        return
    payload = {'etapa': etapa, 'mensagem': mensagem}
    payload.update(extras)
    try:
        on_status(payload)
    except Exception:
        pass


def executar_gemini_com_fallback(
    contents_data: list,
    config_schema: types.GenerateContentConfig,
    titulo_doc: str = 'documento',
    tentativas_por_modelo: int = 3,
    modelos: list[str] | None = None,
    on_status=None,
) -> tuple[dict | None, str | None]:
    try:
        client = _obter_cliente_gemini()
    except Exception as e:
        logger.error('Erro ao inicializar cliente Gemini: %s', e)
        msg = 'Serviço de validação indisponível (GEMINI_API_KEY não configurada).'
        _emitir_status(on_status, 'erro', msg, doc=titulo_doc, erro_tecnico=True)
        return None, msg

    lista_modelos = modelos or obter_modelos_gemini_ativos()

    for index_modelo, modelo in enumerate(lista_modelos, start=1):
        eh_fallback = index_modelo > 1
        for tentativa in range(1, tentativas_por_modelo + 1):
            logger.info(
                'Analisando %s no modelo %s (tentativa %s/%s)',
                titulo_doc,
                modelo,
                tentativa,
                tentativas_por_modelo,
            )
            _emitir_status(
                on_status,
                'analisando',
                f'Analisando {titulo_doc} com IA (tentativa {tentativa}/{tentativas_por_modelo})...',
                doc=titulo_doc,
                modelo=modelo,
                tentativa=tentativa,
                total_tentativas=tentativas_por_modelo,
                eh_fallback=eh_fallback,
            )
            inicio = time.monotonic()
            try:
                response = client.models.generate_content(
                    model=modelo,
                    contents=contents_data,
                    config=config_schema,
                )
                latencia_ms = int((time.monotonic() - inicio) * 1000)
                if not response.text:
                    raise ValueError('Resposta vazia retornada pelo modelo de IA.')

                dados_json = json.loads(response.text.strip())
                _registrar_telemetria_ia(modelo, titulo_doc, 'SUCESSO', latencia_ms, tentativa, eh_fallback)
                _emitir_status(
                    on_status,
                    'doc_ok',
                    f'{titulo_doc} lido com sucesso.',
                    doc=titulo_doc,
                    modelo=modelo,
                )
                return dados_json, None

            except json.JSONDecodeError:
                latencia_ms = int((time.monotonic() - inicio) * 1000)
                _registrar_telemetria_ia(modelo, titulo_doc, 'RETRY', latencia_ms, tentativa, eh_fallback, 'JSON inválido')
                logger.warning(
                    'JSON inválido retornado por %s na tentativa %s para %s.',
                    modelo,
                    tentativa,
                    titulo_doc,
                )
                if tentativa < tentativas_por_modelo:
                    espera = BACKOFF_PROGRESSIVO[min(tentativa - 1, len(BACKOFF_PROGRESSIVO) - 1)]
                    _emitir_status(
                        on_status,
                        'retry',
                        f'Resposta inesperada em {titulo_doc}. Aguardando {espera}s para tentar novamente...',
                        doc=titulo_doc,
                        modelo=modelo,
                        tentativa=tentativa,
                        espera=espera,
                    )
                    time.sleep(espera)
                    continue
                break

            except Exception as e:
                latencia_ms = int((time.monotonic() - inicio) * 1000)
                erro_str = str(e).lower()
                tem_retry = any(cod in erro_str for cod in ERROS_RETRY)
                status_tel = 'RETRY' if (tem_retry and tentativa < tentativas_por_modelo) else ('FALLBACK' if index_modelo < len(lista_modelos) else 'ERRO')
                _registrar_telemetria_ia(modelo, titulo_doc, status_tel, latencia_ms, tentativa, eh_fallback, str(e))
                logger.warning('Erro no modelo %s (%s): %s', modelo, titulo_doc, e)
                if tem_retry and tentativa < tentativas_por_modelo:
                    espera = BACKOFF_PROGRESSIVO[min(tentativa - 1, len(BACKOFF_PROGRESSIVO) - 1)]
                    _emitir_status(
                        on_status,
                        'retry',
                        f'A IA está ocupada no momento. Aguardando {espera}s antes de tentar {titulo_doc} novamente...',
                        doc=titulo_doc,
                        modelo=modelo,
                        tentativa=tentativa,
                        espera=espera,
                    )
                    time.sleep(espera)
                    continue
                if index_modelo < len(lista_modelos):
                    proximo = lista_modelos[index_modelo]
                    espera_fallback = BACKOFF_PROGRESSIVO[0]
                    logger.info('Alternando %s para modelo reserva %s.', titulo_doc, proximo)
                    _emitir_status(
                        on_status,
                        'fallback',
                        f'Ativando fallback para outro motor de IA em {espera_fallback}s...',
                        doc=titulo_doc,
                        modelo_anterior=modelo,
                        modelo_novo=proximo,
                        espera=espera_fallback,
                    )
                    time.sleep(espera_fallback)
                break

    msg_final = 'Todos os serviços de IA estão com alta demanda momentânea. Por favor, tente novamente em alguns instantes.'
    _emitir_status(on_status, 'erro', msg_final, doc=titulo_doc, erro_tecnico=True)
    return None, msg_final


# ==================== FUNÇÕES DE ANÁLISE ====================

def _montar_parts(arquivos: list[tuple[bytes, str]], prompt: str) -> list:
    parts = [types.Part.from_bytes(data=data, mime_type=mime) for data, mime in arquivos]
    parts.append(prompt)
    return parts


def analisa_identidade(arquivos: list[tuple[bytes, str]], on_status=None) -> tuple[dict | None, str | None]:
    if not arquivos:
        return None, 'Nenhum arquivo de identidade enviado.'
    hoje_str = date.today().strftime('%d/%m/%Y')
    prompt = (
        f'Data de referência hoje: {hoje_str}. '
        'Analise as imagens de frente e verso do documento de identidade em conjunto e retorne os dados estruturados.'
        if len(arquivos) > 1
        else f'Data de referência hoje: {hoje_str}. Analise o documento de identidade e retorne os dados estruturados.'
    )
    return executar_gemini_com_fallback(
        _montar_parts(arquivos, prompt),
        generation_config_certidao,
        titulo_doc='Documento de Identidade',
        on_status=on_status,
    )


def analisa_declaracao_escolar(
    file_bytes: bytes,
    mime_type: str,
    ciclo_ano: int | None = None,
    ano_escolar_referencia: int | None = None,
    on_status=None,
) -> tuple[dict | None, str | None]:
    hoje_str = date.today().strftime('%d/%m/%Y')
    anos_str = ', '.join(str(a) for a in sorted(_anos_escolares_aceitos(ciclo_ano, ano_escolar_referencia)))
    prompt = (
        f'Data de referência hoje: {hoje_str}. Anos letivos da campanha: {anos_str}. '
        'Analise este comprovante escolar/acadêmico (declaração, boletim, RA ou boleto de mensalidade) '
        'e extraia os dados, o ano letivo detectado e a data de emissão conforme as regras.'
    )
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], prompt),
        generation_config_declaracao_escolar,
        titulo_doc='Comprovante Escolar',
        on_status=on_status,
    )


def analisa_uniao_estavel(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], 'Analise esta declaração de união estável e extraia os dados conforme as regras.'),
        generation_config_uniao_estavel,
        titulo_doc='União Estável',
        on_status=on_status,
    )


def analisa_guarda_adocao(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    hoje_str = date.today().strftime('%d/%m/%Y')
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], f'Data de referência hoje: {hoje_str}. Analise este documento judicial de guarda para fins de adoção.'),
        generation_config_guarda_adocao,
        titulo_doc='Guarda para Adoção',
        on_status=on_status,
    )


def analisa_certidao_averbacao(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], 'Analise esta certidão de nascimento com averbação de adoção.'),
        generation_config_adocao_averbacao,
        titulo_doc='Certidão com Averbação',
        on_status=on_status,
    )


def analisa_guarda_judicial(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    hoje_str = date.today().strftime('%d/%m/%Y')
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], f'Data de referência hoje: {hoje_str}. Analise este termo ou certidão de guarda judicial.'),
        generation_config_guarda_judicial,
        titulo_doc='Guarda Judicial',
        on_status=on_status,
    )


def analisa_tutela_judicial(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    hoje_str = date.today().strftime('%d/%m/%Y')
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], f'Data de referência hoje: {hoje_str}. Analise este termo de tutela judicial.'),
        generation_config_tutela_judicial,
        titulo_doc='Tutela Judicial',
        on_status=on_status,
    )


def analisa_doc_complementar(file_bytes: bytes, mime_type: str, on_status=None) -> tuple[dict | None, str | None]:
    return executar_gemini_com_fallback(
        _montar_parts([(file_bytes, mime_type)], 'Analise esta certidão de casamento ou divórcio e extraia os nomes.'),
        generation_config_doc_complementar,
        titulo_doc='Documento Complementar',
        on_status=on_status,
    )


# ==================== VALIDADORES DE REGRA DE NEGÓCIO ====================

def valida_dados_crianca_certidao(
    dados_certidao: dict,
    nome_informado: str,
    data_informada: date,
    genero_informado: str,
) -> tuple[bool, str]:
    if not dados_certidao or not dados_certidao.get('documento_valido'):
        return False, mensagem_doc_invalido(dados_certidao, 'uma Certidão de Nascimento ou RG/CIN válido')

    if dados_certidao.get('legivel') is False:
        return False, 'O documento está ilegível. Envie uma foto ou PDF mais nítido.'

    # Rede de segurança Frente/Verso para RG/CIN
    if dados_certidao.get('lado_detectado') == 'frente' and not dados_certidao.get('possui_filiacao'):
        return (
            False,
            'Recebemos apenas a frente do RG/CIN. Envie também a foto do verso (onde constam o nome dos pais e a data de nascimento).',
        )

    nome_cert = padroniza_texto(dados_certidao.get('nome_crianca') or '')
    nome_form = padroniza_texto(nome_informado)
    if not nome_cert:
        return False, 'Não foi possível identificar o nome da criança no documento.'
    if nome_cert != nome_form:
        return False, f"Nome informado não confere com o documento. O documento mostra: {dados_certidao.get('nome_crianca')}."

    data_cert_str = (dados_certidao.get('data_nascimento_crianca') or '').strip()
    if not data_cert_str:
        return False, 'Não foi possível identificar a data de nascimento no documento.'

    data_cert = _parse_data_br(data_cert_str)
    if data_cert is None:
        return False, 'Não foi possível interpretar a data de nascimento extraída do documento.'

    if data_cert != data_informada:
        return (
            False,
            f"Data de nascimento informada ({data_informada.strftime('%d/%m/%Y')}) não confere com o documento ({data_cert_str}).",
        )

    sexo_cert_raw = dados_certidao.get('sexo_crianca') or ''
    if sexo_cert_raw != 'Nao_Identificado' and genero_informado:
        if padroniza_texto(sexo_cert_raw) != padroniza_texto(genero_informado):
            return (
                False,
                f'Sexo informado ({genero_informado}) não confere com o documento ({sexo_cert_raw}).',
            )

    return True, 'Dados da criança conferidos com sucesso.'


def valida_nome_pais_certidao(dados_certidao: dict, nome_colaborador: str) -> tuple[bool, str]:
    nome_pai = (dados_certidao.get('nome_pai') or '').strip()
    nome_mae = (dados_certidao.get('nome_mae') or '').strip()

    if not nome_pai and not nome_mae:
        return (
            False,
            'Não foi possível identificar os nomes dos pais no documento (se enviou RG/CIN, envie também o verso com a filiação).',
        )

    if nome_pai and compara_nomes_flexivel(nome_colaborador, nome_pai):
        return True, f'Nome confere com o pai: {nome_pai}'

    if nome_mae and compara_nomes_flexivel(nome_colaborador, nome_mae):
        return True, f'Nome confere com a mãe: {nome_mae}'

    return (
        False,
        f'O nome do colaborador ({nome_colaborador}) não confere com a filiação extraída '
        f"(Pai: {nome_pai or 'Não consta'} | Mãe: {nome_mae or 'Não consta'}).",
    )


def valida_declaracao_escolar(
    dados_declaracao: dict,
    nome_referencia: str,
    ciclo_ano: int | None = None,
    ano_escolar_referencia: int | None = None,
) -> tuple[bool, str]:
    if not dados_declaracao:
        return False, 'Não foi possível ler o comprovante escolar. Reenvie o arquivo ou tente novamente.'

    if dados_declaracao.get('legivel') is False:
        return False, 'O comprovante escolar anexado está ilegível. Envie uma imagem/PDF mais nítido.'

    tipos_aceitos = {
        'Declaracao_Matricula': 'Declaração/Atestado de Matrícula',
        'Boletim_Escolar': 'Boletim Escolar',
        'Comprovante_RA': 'Comprovante de RA',
        'Boleto_Mensalidade': 'Boleto de Mensalidade Escolar',
    }
    tipo_doc = dados_declaracao.get('tipo_documento')
    if tipo_doc not in tipos_aceitos:
        motivo = dados_declaracao.get('motivo_rejeicao')
        desc = dados_declaracao.get('descricao_conteudo_invalido')
        return False, motivo or (
            mensagem_doc_invalido(dados_declaracao, 'um comprovante escolar aceito (Declaração, Boletim, RA ou Boleto Escolar)')
            if desc
            else 'O arquivo não foi identificado como Declaração, Boletim, RA ou Boleto de Mensalidade Escolar.'
        )

    anos_aceitos = _anos_escolares_aceitos(ciclo_ano, ano_escolar_referencia)
    ano_detectado = dados_declaracao.get('ano_letivo_detectado')
    if ano_detectado is not None:
        try:
            ano_int = int(ano_detectado)
            if ano_int not in anos_aceitos:
                anos_lista = ', '.join(str(a) for a in sorted(anos_aceitos))
                return (
                    False,
                    f'O comprovante escolar é referente ao ano {ano_int}, fora dos anos aceitos ({anos_lista}). '
                    'Envie um comprovante atualizado.',
                )
        except (ValueError, TypeError):
            pass

    nome_doc = (dados_declaracao.get('nome_aluno') or '').strip()
    if not nome_doc:
        return False, f'{tipos_aceitos[tipo_doc]} aceito, mas não foi possível identificar o nome do aluno.'

    if not nomes_correspondem_com_abreviacao(nome_doc, nome_referencia):
        return (
            False,
            f'O nome do aluno no comprovante escolar ({nome_doc}) não confere com o nome do dependente ({nome_referencia}).',
        )

    return True, f'{tipos_aceitos[tipo_doc]} validado(a) com sucesso para {nome_doc}.'


def valida_documento_judicial(
    dados: dict,
    nome_colaborador: str,
    campo_responsavel: str = 'nome_guardiao',
    exigir_fins_adocao: bool = False,
) -> tuple[bool, str, bool]:
    """
    Valida documentos judiciais (A3, C1, C2).
    Retorna: (aprovado: bool, mensagem: str, requer_revisao_rh: bool)
    Se a data de validade estiver vencida, NÃO aprova automaticamente e sinaliza requer_revisao_rh=True.
    """
    if not dados:
        return False, 'Não foi possível ler o documento judicial.', False

    doc_valido = dados.get('documento_judicial_valido') if exigir_fins_adocao else dados.get('documento_valido')
    if not doc_valido:
        return False, mensagem_doc_invalido(dados, 'um documento judicial válido'), False

    legivel = dados.get('legivel_e_autentico') if exigir_fins_adocao else (
        dados.get('legivel') is not False and dados.get('autenticidade_judicial') is not False
    )
    if not legivel:
        return False, 'O documento judicial está ilegível ou sem assinatura/carimbo/validador digital visível.', False

    if exigir_fins_adocao and not dados.get('guarda_para_fins_de_adocao'):
        return False, 'O documento judicial não informa explicitamente que a guarda é para fins de adoção.', False

    nome_resp = (dados.get(campo_responsavel) or '').strip()
    if not nome_resp or not compara_nomes_flexivel(nome_colaborador, nome_resp):
        return (
            False,
            f"O nome do responsável no documento ({nome_resp or 'não identificado'}) não confere com o colaborador ({nome_colaborador}).",
            False,
        )

    data_val_str = dados.get('data_validade')
    data_val = _parse_data_br(data_val_str)
    if data_val is not None and data_val < date.today():
        return (
            False,
            f"Alerta: o documento judicial possui data de validade vencida ({data_val.strftime('%d/%m/%Y')}). "
            'Encaminhado para revisão manual do RH.',
            True,
        )

    return True, 'Documento judicial validado com sucesso.', False


def valida_com_doc_complementar(
    dados: dict,
    nome_banco: str,
    nome_referencia: str,
) -> tuple[bool, str]:
    if not dados or not dados.get('documento_valido'):
        return False, mensagem_doc_invalido(dados, 'uma certidão de casamento ou divórcio válida')

    nome_antes = padroniza_texto(dados.get('nome_antes') or '')
    nome_depois = padroniza_texto(dados.get('nome_depois') or '')
    nome_db = padroniza_texto(nome_banco)
    nome_ref = padroniza_texto(nome_referencia)

    if nome_antes and nome_depois and nome_db in (nome_antes, nome_depois) and nome_ref in (nome_antes, nome_depois):
        return True, 'Vínculo confirmado via alteração de nome no documento complementar.'

    nomes_lista = dados.get('nomes_identificados') or []
    tem_db = any(compara_nomes_flexivel(nome_banco, n) for n in nomes_lista)
    tem_ref = any(compara_nomes_flexivel(nome_referencia, n) for n in nomes_lista)
    if tem_db and tem_ref:
        return True, 'Vínculo confirmado via certidão de casamento/divórcio.'

    return False, 'Não foi possível confirmar o vínculo entre os documentos.'