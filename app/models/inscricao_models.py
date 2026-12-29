from datetime import datetime, timezone
from app.models.models import db


class Edital(db.Model):
    __tablename__ = 'editais'

    id_edital = db.Column(db.Integer, primary_key=True, autoincrement=True)
    codigo = db.Column(db.String(40), unique=True, nullable=False, index=True)
    nome = db.Column(db.String(255), nullable=False)
    ciclo_ano = db.Column(db.Integer, nullable=False, index=True)
    ano_escolar_referencia = db.Column(db.String(10), nullable=False, default='2027')
    descricao = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='RASCUNHO', index=True)
    data_abertura = db.Column(db.DateTime, nullable=True)
    data_fechamento = db.Column(db.DateTime, nullable=True)
    criado_por = db.Column(db.String(255), nullable=True)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    inscricoes = db.relationship('InscricaoDependente', backref='edital', lazy=True)
    inscricoes_jovens = db.relationship('InscricaoJovemAprendiz', backref='edital', lazy=True)
    logs_auditoria = db.relationship('LogAuditoriaInscricao', backref='edital', lazy=True)

    def to_dict(self):
        return {
            'id_edital': self.id_edital,
            'codigo': self.codigo,
            'nome': self.nome,
            'ciclo_ano': self.ciclo_ano,
            'ano_escolar_referencia': self.ano_escolar_referencia,
            'descricao': self.descricao,
            'status': self.status,
            'data_abertura': self.data_abertura.isoformat() if self.data_abertura else None,
            'data_fechamento': self.data_fechamento.isoformat() if self.data_fechamento else None,
            'criado_por': self.criado_por,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
        }





class Colaborador(db.Model):
    __tablename__ = 'colaboradores'

    cracha = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(255), nullable=False)
    cpf = db.Column(db.String(11), nullable=True, index=True)
    data_nascimento = db.Column(db.Date, nullable=True)
    descricao_situacao = db.Column(db.String(100), nullable=True)
    id_cargo = db.Column(db.Integer, nullable=True)
    titulo_reduzido_cargo = db.Column(db.String(255), nullable=True)
    titulo_centro_custo = db.Column(db.String(255), nullable=True)
    nome_filial = db.Column(db.String(255), nullable=True)
    data_demissao = db.Column(db.Date, nullable=True)
    atualizado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self):
        return {
            'cracha': self.cracha,
            'nome': self.nome,
            'data_nascimento': self.data_nascimento.isoformat() if self.data_nascimento else None,
            'descricao_situacao': self.descricao_situacao,
            'id_cargo': self.id_cargo,
            'titulo_reduzido_cargo': self.titulo_reduzido_cargo,
            'titulo_centro_custo': self.titulo_centro_custo,
            'nome_filial': self.nome_filial,
            'data_demissao': self.data_demissao.isoformat() if self.data_demissao else None,
        }


class InscricaoDependente(db.Model):
    __tablename__ = 'inscricoes_dependentes'

    __table_args__ = (
        db.Index(
            'idx_insc_dep_duplicidade',
            'ciclo_ano',
            'nome_filho',
            'data_nascimento',
        ),
        db.Index(
            'idx_insc_dep_edital_status',
            'id_edital',
            'status_validacao',
        ),
    )

    id_inscricao = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_edital = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=False, index=True)
    id_colaborador = db.Column(db.Integer, nullable=False, index=True)
    ciclo_ano = db.Column(db.Integer, nullable=False, index=True)
    campanha = db.Column(db.String(40), nullable=False, index=True)
    nome_filho = db.Column(db.String(255), nullable=False)
    data_nascimento = db.Column(db.Date, nullable=False)
    genero = db.Column(db.String(20), nullable=False)
    escolaridade = db.Column(db.String(50), nullable=False)
    ano_escola = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(255), nullable=True)
    telefone = db.Column(db.String(50), nullable=True)
    fluxo_documento = db.Column(db.String(150), nullable=False)
    modelo_kit_escolhido = db.Column(db.String(50), nullable=False)
    reservou_estoque = db.Column(db.Boolean, nullable=False, default=False)
    status_validacao = db.Column(db.String(30), nullable=False, default='PENDENTE_RH', index=True)
    motivo_ia = db.Column(db.Text, nullable=True)
    urls_documentos_s3 = db.Column(db.JSON, nullable=True)
    tentativas_validacao = db.Column(db.Integer, nullable=False, default=1)
    aceite_ia = db.Column(db.Boolean, nullable=False, default=False)
    aceite_lgpd = db.Column(db.Boolean, nullable=False, default=False)
    aceite_variacao_kit = db.Column(db.Boolean, nullable=False, default=False)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    revisado_por = db.Column(db.String(255), nullable=True)
    revisado_em = db.Column(db.DateTime, nullable=True)
    condicao_especial = db.Column(db.String(40), nullable=True, index=True)
    exige_comprovante_balcao = db.Column(db.Boolean, nullable=False, default=False, index=True)
    aceite_termo_creche = db.Column(db.Boolean, nullable=False, default=False)
    url_comprovante_balcao_s3 = db.Column(db.Text, nullable=True)
    comprovante_conferido_por = db.Column(db.String(255), nullable=True)
    comprovante_conferido_em = db.Column(db.DateTime, nullable=True)


    def to_dict(self):
        return {
            'id_inscricao': self.id_inscricao,
            'id_edital': self.id_edital,
            'id_colaborador': self.id_colaborador,
            'ciclo_ano': self.ciclo_ano,
            'campanha': self.campanha,
            'nome_filho': self.nome_filho,
            'data_nascimento': self.data_nascimento.isoformat() if self.data_nascimento else None,
            'genero': self.genero,
            'escolaridade': self.escolaridade,
            'ano_escola': self.ano_escola,
            'email': self.email,
            'telefone': self.telefone,
            'fluxo_documento': self.fluxo_documento,
            'modelo_kit_escolhido': self.modelo_kit_escolhido,
            'reservou_estoque': self.reservou_estoque,
            'status_validacao': self.status_validacao,
            'motivo_ia': self.motivo_ia,
            'urls_documentos_s3': self.urls_documentos_s3 or [],
            'tentativas_validacao': self.tentativas_validacao,
            'aceite_ia': self.aceite_ia,
            'aceite_lgpd': self.aceite_lgpd,
            'aceite_variacao_kit': self.aceite_variacao_kit,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
            'revisado_por': self.revisado_por,
            'revisado_em': self.revisado_em.isoformat() if self.revisado_em else None,
            'condicao_especial': self.condicao_especial,
            'exige_comprovante_balcao': bool(self.exige_comprovante_balcao),
            'aceite_termo_creche': bool(self.aceite_termo_creche),
            'url_comprovante_balcao_s3': self.url_comprovante_balcao_s3,
            'comprovante_conferido_por': self.comprovante_conferido_por,
            'comprovante_conferido_em': self.comprovante_conferido_em.isoformat() if self.comprovante_conferido_em else None,
        }


class InscricaoJovemAprendiz(db.Model):
    __tablename__ = 'inscricoes_jovens_aprendizes'

    __table_args__ = (
        db.Index(
            'idx_insc_ja_duplicidade',
            'ciclo_ano',
            'id_colaborador',
        ),
        db.Index(
            'idx_insc_ja_edital_status',
            'id_edital',
            'status_validacao',
        ),
    )

    id_inscricao = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_edital = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=False, index=True)
    id_colaborador = db.Column(db.Integer, nullable=False, index=True)
    ciclo_ano = db.Column(db.Integer, nullable=False, index=True)
    campanha = db.Column(db.String(40), nullable=False, index=True)
    nome_jovem = db.Column(db.String(255), nullable=False)
    cpf = db.Column(db.String(11), nullable=True, index=True)
    data_nascimento = db.Column(db.Date, nullable=False)
    genero = db.Column(db.String(20), nullable=False)
    escolaridade = db.Column(db.String(50), nullable=False)
    ano_escola = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(255), nullable=True)
    telefone = db.Column(db.String(50), nullable=True)
    modelo_kit_escolhido = db.Column(db.String(50), nullable=False)
    reservou_estoque = db.Column(db.Boolean, nullable=False, default=False)
    status_validacao = db.Column(db.String(30), nullable=False, default='PENDENTE_RH', index=True)
    motivo_ia = db.Column(db.Text, nullable=True)
    urls_documentos_s3 = db.Column(db.JSON, nullable=True)
    tentativas_validacao = db.Column(db.Integer, nullable=False, default=1)
    aceite_ia = db.Column(db.Boolean, nullable=False, default=False)
    aceite_lgpd = db.Column(db.Boolean, nullable=False, default=False)
    aceite_variacao_kit = db.Column(db.Boolean, nullable=False, default=False)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    revisado_por = db.Column(db.String(255), nullable=True)
    revisado_em = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id_inscricao': self.id_inscricao,
            'id_edital': self.id_edital,
            'id_colaborador': self.id_colaborador,
            'ciclo_ano': self.ciclo_ano,
            'campanha': self.campanha,
            'nome_jovem': self.nome_jovem,
            'cpf': self.cpf,
            'data_nascimento': self.data_nascimento.isoformat() if self.data_nascimento else None,
            'genero': self.genero,
            'escolaridade': self.escolaridade,
            'ano_escola': self.ano_escola,
            'email': self.email,
            'telefone': self.telefone,
            'modelo_kit_escolhido': self.modelo_kit_escolhido,
            'reservou_estoque': self.reservou_estoque,
            'status_validacao': self.status_validacao,
            'motivo_ia': self.motivo_ia,
            'urls_documentos_s3': self.urls_documentos_s3 or [],
            'tentativas_validacao': self.tentativas_validacao,
            'aceite_ia': self.aceite_ia,
            'aceite_lgpd': self.aceite_lgpd,
            'aceite_variacao_kit': self.aceite_variacao_kit,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
            'revisado_por': self.revisado_por,
            'revisado_em': self.revisado_em.isoformat() if self.revisado_em else None,
        }


class ValidacaoOtpInscricao(db.Model):
    __tablename__ = 'validacoes_otp_inscricao'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    email_destino = db.Column(db.String(255), nullable=False)
    telefone_destino = db.Column(db.String(50), nullable=True)
    codigo_hash = db.Column(db.String(255), nullable=False)
    canal_envio = db.Column(db.String(30), nullable=False, default='EMAIL')
    verificado = db.Column(db.Boolean, nullable=False, default=False)
    tentativas_erradas = db.Column(db.Integer, nullable=False, default=0)
    bloqueio_ate = db.Column(db.DateTime, nullable=True)
    expira_em = db.Column(db.DateTime, nullable=False)
    ultimo_envio_em = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class LogAuditoriaInscricao(db.Model):
    __tablename__ = 'logs_auditoria_inscricao'

    id_log = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_edital = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=True, index=True)
    cracha = db.Column(db.Integer, nullable=True, index=True)
    ip_origem = db.Column(db.String(50), nullable=True)
    acao = db.Column(db.String(60), nullable=False, index=True)
    detalhes = db.Column(db.Text, nullable=True)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    def to_dict(self):
        return {
            'id_log': self.id_log,
            'id_edital': self.id_edital,
            'cracha': self.cracha,
            'ip_origem': self.ip_origem,
            'acao': self.acao,
            'detalhes': self.detalhes,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
        }


class TentativaValidacaoIA(db.Model):
    __tablename__ = 'tentativas_validacao_ia'

    __table_args__ = (
        db.UniqueConstraint(
            'cracha',
            'fluxo',
            'nome_slug',
            name='uq_tentativa_ia_colab_fluxo_nome',
        ),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    fluxo = db.Column(db.String(40), nullable=False)
    nome_slug = db.Column(db.String(60), nullable=False)
    ultima_mensagem = db.Column(db.Text, nullable=False)
    tentativas = db.Column(db.Integer, nullable=False, default=1)
    atualizado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

class ConfiguracaoModeloIA(db.Model):
    __tablename__ = 'configuracoes_modelos_ia'

    id = db.Column(db.Integer, primary_key=True, default=1)
    modelos_ordem = db.Column(db.JSON, nullable=False, default=lambda: [
        'gemini-3.1-flash-lite',
        'gemini-3.6-flash',
        'gemini-3.5-flash-lite',
    ])
    atualizado_por = db.Column(db.String(255), nullable=True)
    atualizado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self):
        return {
            'id': self.id,
            'modelos_ordem': list(self.modelos_ordem or []),
            'atualizado_por': self.atualizado_por or '',
            'atualizado_em': self.atualizado_em.isoformat() if self.atualizado_em else None,
        }


class LogTelemetriaIA(db.Model):
    __tablename__ = 'logs_telemetria_ia'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    modelo = db.Column(db.String(80), nullable=False, index=True)
    titulo_doc = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(20), nullable=False, index=True)
    latencia_ms = db.Column(db.Integer, nullable=False, default=0)
    tentativa = db.Column(db.Integer, nullable=False, default=1)
    eh_fallback = db.Column(db.Boolean, nullable=False, default=False)
    erro_resumo = db.Column(db.String(255), nullable=True)
    criado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )    



class ConfiguracaoCampanha(db.Model):
    __tablename__ = 'configuracoes_campanha'

    id = db.Column(db.Integer, primary_key=True, default=1)
    id_edital_ativo = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=True)
    ciclo_ano = db.Column(db.Integer, nullable=False, default=2026)
    campanha_atual = db.Column(db.String(40), nullable=False, default='2026_ETAPA_3')
    ano_escolar_referencia = db.Column(db.String(10), nullable=False, default='2027')
    inscricoes_abertas = db.Column(db.Boolean, nullable=False, default=False)
    controlar_estoque_inscricao = db.Column(db.Boolean, nullable=False, default=True)
    usar_ia_automatica = db.Column(db.Boolean, nullable=False, default=True)
    permitir_inscricao_medicos = db.Column(db.Boolean, nullable=False, default=True)
    mensagem_fechamento = db.Column(db.Text, nullable=True)
    atualizado_por = db.Column(db.String(255), nullable=True)
    atualizado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    edital_ativo = db.relationship('Edital', foreign_keys=[id_edital_ativo])

    def to_dict(self):
        return {
            'id': self.id,
            'id_edital_ativo': self.id_edital_ativo,
            'edital_ativo': self.edital_ativo.to_dict() if self.edital_ativo else None,
            'ciclo_ano': self.ciclo_ano,
            'campanha_atual': self.campanha_atual,
            'ano_escolar_referencia': self.ano_escolar_referencia,
            'inscricoes_abertas': self.inscricoes_abertas,
            'controlar_estoque_inscricao': self.controlar_estoque_inscricao,
            'usar_ia_automatica': self.usar_ia_automatica,
            'permitir_inscricao_medicos': bool(self.permitir_inscricao_medicos),
            'mensagem_fechamento': self.mensagem_fechamento,
            'atualizado_por': self.atualizado_por,
            'atualizado_em': self.atualizado_em.isoformat() if self.atualizado_em else None,
        }

class ChaveIdempotencia(db.Model):
    __tablename__ = 'chaves_idempotencia'

    chave = db.Column(db.String(64), primary_key=True)
    endpoint = db.Column(db.String(120), nullable=False, index=True)
    cracha = db.Column(db.Integer, nullable=True, index=True)
    hash_payload = db.Column(db.String(64), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='PROCESSANDO', index=True)
    http_status = db.Column(db.Integer, nullable=True)
    resposta_json = db.Column(db.JSON, nullable=True)
    criado_em = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    atualizado_em = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    expira_em = db.Column(db.DateTime, nullable=False, index=True)    



class LogSyncColaborador(db.Model):
    __tablename__ = 'logs_sync_colaboradores'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    origem = db.Column(db.String(40), nullable=False, default='AGENTE_SENIOR')
    executado_por = db.Column(db.String(120), nullable=True)
    status = db.Column(db.String(20), nullable=False, index=True)
    total_recebido = db.Column(db.Integer, nullable=False, default=0)
    total_unicos = db.Column(db.Integer, nullable=False, default=0)
    inseridos = db.Column(db.Integer, nullable=False, default=0)
    atualizados = db.Column(db.Integer, nullable=False, default=0)
    sem_alteracao = db.Column(db.Integer, nullable=False, default=0)
    novos_desligados = db.Column(db.Integer, nullable=False, default=0)
    desligados_com_pendencia = db.Column(db.Integer, nullable=False, default=0)
    duracao_ms = db.Column(db.Integer, nullable=False, default=0)
    metadados_json = db.Column(db.JSON, nullable=True)
    erro_detalhe = db.Column(db.Text, nullable=True)
    criado_em = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    def to_dict(self):
        return {
            'id': self.id,
            'origem': self.origem,
            'executado_por': self.executado_por or '',
            'status': self.status,
            'total_recebido': self.total_recebido,
            'total_unicos': self.total_unicos,
            'inseridos': self.inseridos,
            'atualizados': self.atualizados,
            'sem_alteracao': self.sem_alteracao,
            'novos_desligados': self.novos_desligados,
            'desligados_com_pendencia': self.desligados_com_pendencia,
            'duracao_ms': self.duracao_ms,
            'metadados_json': self.metadados_json or {},
            'erro_detalhe': self.erro_detalhe,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
        }

class LoteReciclagem(db.Model):
    __tablename__ = 'lotes_reciclagem'

    id_lote = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_edital = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=False, index=True)
    executado_por = db.Column(db.String(255), nullable=False)
    executado_em = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    total_registros = db.Column(db.Integer, nullable=False, default=0)
    total_kits_liberados = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(30), nullable=False, default='ATIVO', index=True)
    observacao = db.Column(db.Text, nullable=True)

    itens = db.relationship('ItemReciclagemAuditoria', backref='lote', lazy=True)

    def to_dict(self):
        return {
            'id_lote': self.id_lote,
            'id_edital': self.id_edital,
            'executado_por': self.executado_por,
            'executado_em': self.executado_em.isoformat() if self.executado_em else None,
            'total_registros': self.total_registros,
            'total_kits_liberados': self.total_kits_liberados,
            'status': self.status,
            'observacao': self.observacao or '',
        }


class ItemReciclagemAuditoria(db.Model):
    __tablename__ = 'itens_reciclagem_auditoria'

    id_item = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_lote = db.Column(db.Integer, db.ForeignKey('lotes_reciclagem.id_lote'), nullable=False, index=True)
    tipo_publico = db.Column(db.String(30), nullable=False)
    id_inscricao = db.Column(db.Integer, nullable=True, index=True)
    id_retirada = db.Column(db.Integer, nullable=True, index=True)
    codigo_retirada = db.Column(db.String(36), nullable=True, index=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    nome_colaborador = db.Column(db.String(255), nullable=False)
    motivo_desligamento = db.Column(db.String(100), nullable=True)
    data_demissao = db.Column(db.Date, nullable=True)
    snapshot_anterior_json = db.Column(db.JSON, nullable=False)
    revertido = db.Column(db.Boolean, nullable=False, default=False, index=True)
    revertido_por = db.Column(db.String(255), nullable=True)
    revertido_em = db.Column(db.DateTime, nullable=True)
    motivo_reversao = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return {
            'id_item': self.id_item,
            'id_lote': self.id_lote,
            'tipo_publico': self.tipo_publico,
            'id_inscricao': self.id_inscricao,
            'id_retirada': self.id_retirada,
            'codigo_retirada': self.codigo_retirada,
            'cracha': self.cracha,
            'nome_colaborador': self.nome_colaborador,
            'motivo_desligamento': self.motivo_desligamento or '',
            'data_demissao': self.data_demissao.isoformat() if self.data_demissao else None,
            'snapshot_anterior_json': self.snapshot_anterior_json or {},
            'revertido': bool(self.revertido),
            'revertido_por': self.revertido_por or '',
            'revertido_em': self.revertido_em.isoformat() if self.revertido_em else None,
            'motivo_reversao': self.motivo_reversao or '',
        }

class AuditoriaSanitizacao(db.Model):
    __tablename__ = 'auditoria_sanitizacao'

    id_auditoria = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tipo_publico = db.Column(db.String(30), nullable=False)
    id_retirada = db.Column(db.Integer, nullable=False, index=True)
    codigo_retirada = db.Column(db.String(36), nullable=True, index=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    tipo_inconsistencia = db.Column(db.String(40), nullable=False, index=True)
    origem_deteccao = db.Column(db.String(20), nullable=False, default='REGEX')
    confianca = db.Column(db.Float, nullable=True)
    justificativa = db.Column(db.Text, nullable=True)
    snapshot_anterior_json = db.Column(db.JSON, nullable=False)
    snapshot_novo_json = db.Column(db.JSON, nullable=False)
    aplicado_por = db.Column(db.String(255), nullable=False)
    aplicado_em = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    revertido = db.Column(db.Boolean, nullable=False, default=False, index=True)
    revertido_por = db.Column(db.String(255), nullable=True)
    revertido_em = db.Column(db.DateTime, nullable=True)
    motivo_reversao = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return {
            'id_auditoria': self.id_auditoria,
            'tipo_publico': self.tipo_publico,
            'id_retirada': self.id_retirada,
            'codigo_retirada': self.codigo_retirada,
            'cracha': self.cracha,
            'tipo_inconsistencia': self.tipo_inconsistencia,
            'origem_deteccao': self.origem_deteccao,
            'confianca': self.confianca,
            'justificativa': self.justificativa or '',
            'snapshot_anterior_json': self.snapshot_anterior_json or {},
            'snapshot_novo_json': self.snapshot_novo_json or {},
            'aplicado_por': self.aplicado_por,
            'aplicado_em': self.aplicado_em.isoformat() if self.aplicado_em else None,
            'revertido': bool(self.revertido),
            'revertido_por': self.revertido_por or '',
            'revertido_em': self.revertido_em.isoformat() if self.revertido_em else None,
            'motivo_reversao': self.motivo_reversao or '',
        }

class ConviteExcecaoMatricula(db.Model):
    __tablename__ = 'convites_excecao_matricula'

    id_convite = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_edital = db.Column(db.Integer, db.ForeignKey('editais.id_edital'), nullable=False, index=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    nome_dependente_previsto = db.Column(db.String(255), nullable=True)
    motivo = db.Column(db.String(255), nullable=True)
    codigo_convite = db.Column(db.String(32), unique=True, nullable=False, index=True)
    usado = db.Column(db.Boolean, nullable=False, default=False, index=True)
    usado_em = db.Column(db.DateTime, nullable=True)
    criado_por = db.Column(db.String(255), nullable=False)
    criado_em = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    expira_em = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id_convite': self.id_convite,
            'id_edital': self.id_edital,
            'cracha': self.cracha,
            'nome_dependente_previsto': self.nome_dependente_previsto or '',
            'motivo': self.motivo or '',
            'codigo_convite': self.codigo_convite,
            'usado': bool(self.usado),
            'usado_em': self.usado_em.isoformat() if self.usado_em else None,
            'criado_por': self.criado_por,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
            'expira_em': self.expira_em.isoformat() if self.expira_em else None,
        }    


    
    
    
    
    