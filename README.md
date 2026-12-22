# vbox-lab

Ferramenta completa, leve e intuitiva em Python (**apenas biblioteca padrão**) para automatizar máquinas virtuais no **VirtualBox** com `VBoxManage`.

![Preview do menu interativo do vbox-lab](assets/preview.png)

## Recursos

- **Catálogo de Distros + Download automático com SHA256**: Debian 8 (Jessie), openSUSE Leap 15.6, openSUSE Tumbleweed, Debian 12, Debian atual, Ubuntu 24.04 LTS e Alpine Linux.
- **Instalação 100% automática (`--unattended`)**: instala o SO via `VBoxManage unattended install` sem precisar clicar nas telas.
- **Linked Clones (único ou em lote)**: clona templates em segundos atribuindo nomes e portas SSH livres automaticamente.
- **Acesso SSH em 1 clique + Provisionamento (`scripts/post_install/`)**: detecta a porta NAT da VM, abre `ssh` direto ou envia/executa scripts prontos (`debian-jessie.sh` com fix de `archive.debian.org`, `opensuse.sh` com `zypper`, `debian-ubuntu.sh`).
- **Checkpoints (Snapshots)**: cria, lista, restaura (rollback) e apaga snapshots pelo menu ou CLI.
- **Gerenciador de ISOs**: mostra espaço ocupado em `isos/`, calcula SHA256 e limpa arquivos antigos.
- **Perfis prontos em `configs/`**: `dev`, `minimal`, `server` e `isolated` (rede interna sem internet).

---

## Como usar (jeito mais fácil)

Rode sem argumentos para abrir o **menu interativo**:

```powershell
.\lab.bat
```
*(Ou `python lab.py` em qualquer sistema.)*

### Fluxo completo em 3 etapas
1. **`[1] Criar VM Base (Distro / ISO)`** — Escolha a distro (ex.: Debian Jessie ou openSUSE), baixe a ISO com validação SHA256 (ou use uma ISO local) e escolha instalação interativa ou **Unattended (automática)**.
2. **`[4] Finalizar / Cadastrar Template`** — Após desligar a VM instalada, ejeta a ISO, ajusta o boot para o disco, cria o snapshot `clean-base` e grava em `templates.json`.
3. **`[2] Criar Linked Clone (1 ou lote)`** — Suba 1 ou várias VMs de uma vez; depois use **`[3] Gerenciar VMs`** para conectar via SSH, rodar scripts `post_install` ou criar/restaurar checkpoints.

---

## Estrutura do projeto

```text
vbox-lab/
├── assets/
│   └── preview.png             # Preview do menu interativo
├── configs/
│   ├── dev.json                # 2 vCPU, 2 GB RAM, NAT + Host-Only
│   ├── minimal.json            # 1 vCPU, 1 GB RAM, NAT (ideal para Jessie/Alpine)
│   ├── server.json             # 2 vCPU, 4 GB RAM, NAT + Host-Only
│   └── isolated.json           # 1 vCPU, 1 GB RAM, rede interna isolada (sem internet)
├── isos/                       # Cache local das ISOs baixadas (ignorado pelo Git)
├── scripts/
│   └── post_install/
│       ├── debian-jessie.sh    # Fix archive.debian.org + utilitários básicos
│       ├── opensuse.sh         # Refresh + instalação via zypper
│       ├── debian-ubuntu.sh    # Atualização + utilitários via apt
│       └── example-setup.sh    # Modelo genérico
├── distros.json                # Catálogo de distros (ISOs + SHA256 + unattended)
├── templates.example.json      # Modelo de cadastro de templates (templates.json é local)
├── lab.py                      # CLI principal + menu interativo estilizado
├── lab.bat                     # Atalho Windows (UTF-8)
├── .gitignore                  # Ignora ISOs, discos virtuais e estado local
├── .gitattributes              # Garante LF em scripts .sh e CRLF em .bat
└── README.md                   # Este guia
```

## Comandos diretos (CLI)

```bash
# Catálogo, perfis e cache de ISOs
python lab.py distros
python lab.py configs
python lab.py isos
python lab.py isos --clean

# Criar VM base (manual ou 100% automática com --unattended)
python lab.py base -d debian-jessie
python lab.py base -d opensuse-leap --unattended --user lab --password minhasenha

# Criar 1 Linked Clone ou um lote de 3 VMs com portas SSH sequenciais
python lab.py new dev-01 -t debian-jessie -c minimal --start
python lab.py batch node -n 3 -t opensuse-leap -c dev --start

# SSH em 1 clique e provisionamento remoto
python lab.py ssh dev-01 -u lab
python lab.py provision dev-01 debian-jessie -u lab

# Checkpoints (Snapshots) e rollback
python lab.py snapshot dev-01 antes-update
python lab.py restore dev-01 antes-update --force

# Simular qualquer comando sem executar
python lab.py base -d opensuse-leap --unattended --dry-run
```
