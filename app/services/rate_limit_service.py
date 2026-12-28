import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_ultimo_acesso: dict[str, float] = {}
_historico_janela: dict[str, deque[float]] = defaultdict(deque)


def verificar_rate_limit(
    chave: str,
    cooldown_segundos: float = 5.0,
    max_requisicoes: int | None = None,
    janela_segundos: float = 60.0,
) -> tuple[bool, int, str]:
    agora = time.monotonic()

    with _lock:
        ultimo = _ultimo_acesso.get(chave)
        if ultimo is not None and cooldown_segundos > 0:
            decorrido = agora - ultimo
            if decorrido < cooldown_segundos:
                restante = max(1, int(round(cooldown_segundos - decorrido)))
                return (
                    False,
                    restante,
                    f'Aguarde {restante} segundo(s) antes de enviar uma nova validação.',
                )

        if max_requisicoes is not None and janela_segundos > 0:
            fila = _historico_janela[chave]
            limite = agora - janela_segundos
            while fila and fila[0] <= limite:
                fila.popleft()

            if len(fila) >= max_requisicoes:
                restante = max(1, int(round((fila[0] + janela_segundos) - agora)))
                return (
                    False,
                    restante,
                    f'Limite de tentativas atingido. Aguarde {restante} segundo(s) para tentar novamente.',
                )
            fila.append(agora)

        _ultimo_acesso[chave] = agora

    return True, 0, ''


def limpar_rate_limit(chave: str) -> None:
    with _lock:
        _ultimo_acesso.pop(chave, None)
        _historico_janela.pop(chave, None)