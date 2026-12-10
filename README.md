# OpenWrt Essential

Integração do Home Assistant para redes com roteador e pontos de acesso **OpenWrt**, falando direto com o `ubus` de cada aparelho (sem nuvem, sem pacotes extras nos roteadores).

- **Presença**: um rastreador por aparelho da rede (Wi-Fi em qualquer AP, ou cabo pelo ARP do roteador), com tempo de ausência configurável para não oscilar.
- **Wi-Fi por ponto de acesso**: em qual AP, SSID e banda cada cliente está, sinal em dBm, qualidade em %, taxas de RX/TX e há quanto tempo está conectado. Em roaming, vale o AP de melhor sinal.
- **IP fixo**: chave "IP fixo" em cada aparelho (cria/remove a reserva DHCP no roteador) e os serviços `openwrt_essential.reservar_ip` / `openwrt_essential.remover_reserva` para escolher outro IP.
- **Estado de cada roteador/AP**: CPU (%), carga, memória, armazenamento (root e tmp), temperatura (quando o aparelho tem sensor), ligado desde, firmware/kernel, clientes Wi-Fi por rede, aparelhos em casa, WAN conectada e IP da WAN.

## Credenciais: a senha do administrador não é guardada

Na configuração, você informa o usuário e a senha de administrador **uma única vez**. A integração confere a senha pelo `ubus` e abre **uma única conexão SSH** para:

1. criar a ACL `/usr/share/rpcd/acl.d/homeassistant.json`, com o mínimo necessário:
   - leitura: `system` (board, info), `network.interface dump`, `iwinfo` (devices, info, assoclist), `luci-rpc` (leases e nomes), `uci` das configurações `dhcp`, `wireless` e `system`, e os arquivos `/proc/net/arp`, `/proc/stat` e o sensor de temperatura;
   - escrita: só `uci` da configuração `dhcp` (reservas de IP), e só no roteador principal. Pontos de acesso ficam somente leitura;
2. criar o login `homeassistant` no `/etc/config/rpcd` com uma senha aleatória de 40 caracteres. O aparelho guarda apenas o hash SHA-512 (`$6$`);
3. recarregar o `rpcd`, fechar o SSH, descartar a senha do administrador e conferir o novo acesso pelo `ubus`.

Por que SSH: pela API web (`ubus`/`rpcd`) nem o root pode gravar arquivos de ACL nem a configuração `rpcd` — o LuCI só libera alguns caminhos. Depois desse passo, o SSH não é mais usado. Requisito: login por senha do root ativo no SSH (Sistema → Administração → Acesso SSH), padrão do OpenWrt.

O Home Assistant guarda somente a senha aleatória desse usuário restrito. Se ela vazar, quem a tiver consegue ler a rede e alterar reservas de IP, mas não consegue trocar senhas, regras de firewall, Wi-Fi nem instalar nada.

Para revogar: apague a seção `login` do usuário `homeassistant` em `/etc/config/rpcd` e o arquivo de ACL, e reinicie o `rpcd`. A integração pede então a senha do administrador de novo (reautenticação) para recriar o acesso.

A conexão usa HTTPS quando o aparelho oferece (o certificado autoassinado do OpenWrt é aceito), e HTTP caso contrário.

## Instalação

**HACS / Marketplace:** adicione este repositório como *Integração* em *Repositórios personalizados* e instale **OpenWrt Essential**.

**Manual:** copie `custom_components/openwrt_essential` para `<config>/custom_components/` e reinicie o Home Assistant.

## Configuração

1. **Configurações → Dispositivos e serviços → Adicionar integração → OpenWrt Essential.**
2. Informe o roteador principal (o servidor DHCP), o usuário administrador (normalmente `root`) e a senha.
3. Na integração, use **Adicionar ponto de acesso**. A lista já sugere os aparelhos OpenWrt encontrados na rede.

Opções (**Configurar**):

| Opção | Padrão | Para quê |
|---|---|---|
| Considerar ausente após | 180 s | Tempo sem ver o aparelho até marcá-lo fora de casa. Celulares dormem o Wi-Fi; valores muito baixos oscilam. |
| Intervalo de leitura | 30 s | De quanto em quanto tempo os aparelhos são consultados. |
| Rastrear novos aparelhos | ligado | Cria rastreador, sinal e IP fixo para cada aparelho que se conectar. |

Clientes antigos podem ser apagados na página do dispositivo (**Excluir**).

## Requisitos

- OpenWrt com LuCI (o `rpcd` com os módulos `file` e `luci-rpc`, presentes em qualquer instalação com LuCI) e `iwinfo` para o Wi-Fi.
- Usuário administrador com acesso total ao ubus (o `root`).

## Por que ubus e não MQTT

MQTT exigiria um broker, pacotes e scripts em cada roteador, e mais uma credencial guardada em cada um. O `ubus` já vem no OpenWrt, permite ACL por método e não precisa de nada instalado. A presença é lida a cada intervalo (30 s por padrão), e o tempo de ausência absorve a diferença para um evento instantâneo.

## Desenvolvimento

A camada `api/` não depende do Home Assistant e é testada com um roteador falso em memória:

```
python -m unittest discover -s tests -v
```

Arquitetura:

| Camada | Responsabilidade |
|---|---|
| `api/ubus.py` | JSON-RPC do ubus, sessão e relogin; transporte HTTP injetado |
| `api/openwrt.py` | leituras e reservas de IP de um aparelho |
| `api/modelo.py` | modelo de dados e consolidação da rede (roaming, ARP, leases, reservas) |
| `api/provisionamento.py` + `api/cripto.py` | script idempotente: usuário dedicado, ACL mínima e hash SHA-512 crypt |
| `api/ssh.py` | execução única do script por SSH (sem guardar senha nem chave) |
| `conexao.py` | fábrica única de conexões (detecta HTTPS/HTTP) |
| `coordinator.py` | leitura paralela dos aparelhos, presença e clientes conhecidos |
| `entity.py` | bases das entidades de aparelho e de cliente |
| plataformas | `sensor`, `binary_sensor`, `device_tracker`, `switch` |

## Licença

MIT
