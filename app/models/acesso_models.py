from datetime import datetime, timezone
from app.models.models import db


class PerfilAcesso(db.Model):
    __tablename__ = 'perfis_acesso'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    codigo = db.Column(db.String(40), unique=True, nullable=False, index=True)
    nome = db.Column(db.String(80), nullable=False)
    descricao = db.Column(db.String(255), nullable=True)
    permissoes = db.Column(db.JSON, nullable=False, default=list)
    is_superadmin = db.Column(db.Boolean, nullable=False, default=False)
    is_sistema = db.Column(db.Boolean, nullable=False, default=False)
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    atualizado_em = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    convites = db.relationship('ConviteAcesso', backref='perfil', lazy=True)

    def to_dict(self, qtd_usuarios: int = 0):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nome': self.nome,
            'descricao': self.descricao or '',
            'permissoes': list(self.permissoes or []),
            'is_superadmin': bool(self.is_superadmin),
            'is_sistema': bool(self.is_sistema),
            'ativo': bool(self.ativo),
            'qtd_usuarios': qtd_usuarios,
            'criado_em': self.criado_em.isoformat() if self.criado_em else None,
            'atualizado_em': self.atualizado_em.isoformat() if self.atualizado_em else None,
        }


class ConviteAcesso(db.Model):
    __tablename__ = 'convites_acesso'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    codigo_ativacao = db.Column(db.String(16), unique=True, nullable=False, index=True)
    cracha = db.Column(db.Integer, nullable=False, index=True)
    nome_convidado = db.Column(db.String(255), nullable=False)
    email_destino = db.Column(db.String(255), nullable=False, index=True)
    perfil_id = db.Column(db.Integer, db.ForeignKey('perfis_acesso.id'), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default='DISPONIVEL', index=True)
    expira_em = db.Column(db.DateTime, nullable=False)
    criado_por_id = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'), nullable=True)
    utilizado_em = db.Column(db.DateTime, nullable=True)
    criado_em = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    criado_por = db.relationship('Usuario', foreign_keys=[criado_por_id], lazy=True)

    def esta_expirado(self) -> bool:
        agora = datetime.now(timezone.utc)
        expira = self.expira_em
        if expira is None:
            return True
        if expira.tzinfo is None:
            expira = expira.replace(tzinfo=timezone.utc)
        return agora > expira

    def status_efetivo(self) -> str:
        if self.status == 'DISPONIVEL' and self.esta_expirado():
            return 'EXPIRADO'
        return self.status

    def to_dict(self):
        return {
            'id': self.id,
            'codigo_ativacao': self.codigo_ativacao,
            'cracha': self.cracha,
            'nome_convidado': self.nome_convidado,
            'email_destino': self.email_destino,
            'perfil_id': self.perfil_id,
            'perfil_nome': self.perfil.nome if self.perfil else None,
            'perfil_codigo': self.perfil.codigo if self.perfil else None,
            'status': self.status_efetivo(),
            'expira_em': self.expira_em.strftime('%d/%m/%Y %H:%M') if self.expira_em else None,
            'utilizado_em': self.utilizado_em.strftime('%d/%m/%Y %H:%M') if self.utilizado_em else None,
            'criado_em': self.criado_em.strftime('%d/%m/%Y %H:%M') if self.criado_em else None,
        }