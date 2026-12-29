import os
from datetime import timedelta
from flask import Flask, render_template, session, redirect, url_for, request
from dotenv import load_dotenv
from werkzeug.middleware.proxy_fix import ProxyFix
from app.models import db, Usuario
from app.services.acesso_service import tem_permissao
from app.controllers.api_routes import api_bp

raiz_projeto = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
env_path = os.path.join(raiz_projeto, '.env')

if os.path.exists(env_path):
    load_dotenv(env_path)
else:
    load_dotenv()


def create_app():
    base_dir = os.path.abspath(os.path.dirname(__file__))
    template_dir = os.path.join(base_dir, 'views', 'html')
    static_dir = os.path.join(base_dir, 'views')

    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
    app.secret_key = os.getenv('SECRET_KEY', 'chave_secreta_funfarme_2026')

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_SECURE'] = False
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=8)

    database_url = os.getenv('DATABASE_URL')
    if not database_url:
        raise ValueError(f"DATABASE_URL não configurada em: {env_path}")

    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)

    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    pool_size = int(os.getenv('DB_POOL_SIZE', 5))
    max_overflow = int(os.getenv('DB_MAX_OVERFLOW', 5))
    pool_timeout = int(os.getenv('DB_POOL_TIMEOUT', 10))
    lock_timeout_ms = int(os.getenv('DB_LOCK_TIMEOUT_MS', 4000))
    statement_timeout_ms = int(os.getenv('DB_STATEMENT_TIMEOUT_MS', 10000))

    engine_options = {
        'pool_size': pool_size,
        'max_overflow': max_overflow,
        'pool_recycle': 300,
        'pool_pre_ping': True,
        'pool_timeout': pool_timeout
    }

    if "postgresql" in database_url:
        engine_options['connect_args'] = {
            'options': f'-c lock_timeout={lock_timeout_ms}ms -c statement_timeout={statement_timeout_ms}ms'
        }

    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = engine_options

    db.init_app(app)

    @app.after_request
    def adicionar_cabecalhos_no_cache(response):
        if not request.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
        return response

    @app.route('/')
    def index():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        return render_template(
            'index.html',
            usuario=session.get('usuario_nome'),
            perfil=session.get('usuario_perfil'),
            perfil_nome=session.get('usuario_perfil_nome') or session.get('usuario_perfil'),
            permissoes=session.get('usuario_permissoes') or [],
            is_superadmin=bool(session.get('usuario_is_superadmin', False)),
        )

    @app.route('/login')
    def login_page():
        return render_template('login.html')

    @app.route('/logout')
    def logout():
        user_id = session.get('usuario_id')
        token_local = session.get('session_token')

        if user_id and token_local:
            db.session.expire_all()
            user = Usuario.query.get(user_id)
            if user and user.session_token == token_local:
                user.session_token = None
                db.session.commit()

        session.clear()
        return redirect(url_for('login_page'))

    @app.route('/entregar-kit')
    def entregar_kit():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        return render_template('cartao_retirada.html')

    @app.route('/historico')
    def historico():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        return render_template('historico.html')

    @app.route('/gerar-acesso')
    def gerar_acesso():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        if not tem_permissao('acessos.gerenciar'):
            return redirect(url_for('index'))
        return render_template('gerar_acesso.html')

    @app.route('/dashboard')
    def dashboard():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        if not tem_permissao('dashboard.ver'):
            return redirect(url_for('index'))
        return render_template('dashboard.html')

    @app.route('/estoque')
    def estoque():
        if 'usuario_id' not in session:
            return redirect(url_for('login_page'))
        if not tem_permissao('estoque.ver'):
            return redirect(url_for('index'))
        return render_template('estoque.html')

    app.register_blueprint(api_bp)

    from app.controllers.portal_qrcode_controller import portal_qrcode_bp
    app.register_blueprint(portal_qrcode_bp)

    from app.controllers.config_campanha_controller import config_campanha_bp
    app.register_blueprint(config_campanha_bp)

    from app.controllers.inscricao_controller import inscricao_bp
    app.register_blueprint(inscricao_bp)

    from app.controllers.acessos_controller import acessos_bp
    app.register_blueprint(acessos_bp)

    from app.controllers.revisao_rh_controller import revisao_rh_bp
    app.register_blueprint(revisao_rh_bp)


    from app.controllers.reciclagem_controller import reciclagem_bp
    app.register_blueprint(reciclagem_bp)

    from app.controllers.sanitizacao_controller import sanitizacao_bp
    app.register_blueprint(sanitizacao_bp)

    return app