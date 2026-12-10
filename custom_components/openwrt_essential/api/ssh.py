"""Execução pontual por SSH, usada só no provisionamento.

A conexão é aberta com a senha digitada no formulário, roda um script e fecha.
Nada é guardado: nem a senha, nem a chave do aparelho (a rede é a LAN local e o
acesso dedicado criado depois é conferido pelo ubus).
"""
from __future__ import annotations

import asyncssh

from .ubus import ErroAutenticacao, ErroConexao, ErroUbus

PORTA_PADRAO = 22
TEMPO_LIMITE_S = 30


class SshSenhaRecusada(ErroAutenticacao):
    """O SSH recusou a senha (que o ubus aceitou): login por senha desativado?"""


class SshIndisponivel(ErroConexao):
    """Porta SSH fechada ou sem resposta."""


def executor_ssh(host: str, usuario: str, senha: str, porta: int = PORTA_PADRAO):
    """Devolve um executor (script → None) para :func:`provisionar`."""

    async def executar(script: str) -> None:
        try:
            async with asyncssh.connect(
                host, port=porta, username=usuario, password=senha,
                known_hosts=None, client_keys=None, agent_path=None,
                connect_timeout=TEMPO_LIMITE_S,
            ) as conexao:
                r = await conexao.run("sh -s", input=script, timeout=TEMPO_LIMITE_S)
        except asyncssh.PermissionDenied as err:
            raise SshSenhaRecusada("SSH recusou usuário/senha") from err
        except (OSError, asyncssh.Error, TimeoutError) as err:
            raise SshIndisponivel(f"SSH indisponível em {host}:{porta}: {err}") from err
        if r.exit_status != 0:
            raise ErroUbus(f"script de provisionamento saiu com {r.exit_status}: {(r.stderr or '').strip()[-500:]}")

    return executar
