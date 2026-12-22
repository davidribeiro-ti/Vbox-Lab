#!/usr/bin/env python3
"""
vbox-lab: Ferramenta simples e intuitiva (Python stdlib) para criar VMs base
a partir de ISOs (Debian Jessie, openSUSE, Ubuntu, etc.), instalar em modo
automático (Unattended), gerenciar Linked Clones (único ou lote), acessar via
SSH, executar scripts post_install e controlar snapshots/ISOs no VirtualBox.

Execute sem argumentos (`python lab.py`) para abrir o menu interativo.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_FILE = BASE_DIR / "templates.json"
DISTROS_FILE = BASE_DIR / "distros.json"
CONFIGS_DIR = BASE_DIR / "configs"
SCRIPTS_DIR = BASE_DIR / "scripts" / "post_install"
ISOS_DIR = BASE_DIR / "isos"

# Garante saída UTF-8 segura no Windows (CMD / PowerShell)
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


class LabError(Exception):
    """Erro operacional do vbox-lab."""


# ---------------------------------------------------------------------------
# Motor visual do terminal (ANSI + caixas arredondadas, 100% stdlib)
# ---------------------------------------------------------------------------

ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def _supports_color() -> bool:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return False
    if os.name == "nt":
        os.system("")
    return True


USE_COLOR = _supports_color()
UI_WIDTH = 86


def style(text: str, code: str) -> str:
    if not USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def visible_len(text: str) -> int:
    return len(ANSI_RE.sub("", text))


def pad_right(text: str, width: int) -> str:
    extra = width - visible_len(text)
    return text + (" " * max(0, extra))


def c_brand(text: str) -> str:
    return style(text, "1;36")


def c_accent(text: str) -> str:
    return style(text, "1;34")


def c_title(text: str) -> str:
    return style(text, "1;97")


def c_ok(text: str) -> str:
    return style(text, "1;32")


def c_warn(text: str) -> str:
    return style(text, "1;33")


def c_err(text: str) -> str:
    return style(text, "1;31")


def c_dim(text: str) -> str:
    return style(text, "90")


def c_badge(text: str, bg_code: str = "1;30;46") -> str:
    return style(f" {text} ", bg_code)


def clear_screen() -> None:
    if sys.stdout.isatty():
        os.system("cls" if os.name == "nt" else "clear")


def print_rule(label: str = "", width: int = UI_WIDTH) -> None:
    if not label:
        print(c_dim("─" * width))
        return
    prefix = f"── {label} "
    rem = max(4, width - visible_len(prefix))
    print(c_dim("── ") + c_title(label) + " " + c_dim("─" * rem))


def print_panel(title: str, lines: list[str], *, width: int = UI_WIDTH, border_fn=c_dim) -> None:
    inner = width - 4
    title_str = f" {title} " if title else ""
    top_fill = max(1, width - 2 - visible_len(title_str) - 1)
    print(border_fn("╭─") + c_brand(title_str) + border_fn("─" * top_fill + "╮"))
    for line in lines:
        if visible_len(line) > inner:
            plain = ANSI_RE.sub("", line)
            chunks = [plain[i : i + inner] for i in range(0, len(plain), inner)] or [""]
            for chunk in chunks:
                print(border_fn("│ ") + pad_right(chunk, inner) + border_fn(" │"))
        else:
            print(border_fn("│ ") + pad_right(line, inner) + border_fn(" │"))
    print(border_fn("╰" + "─" * (width - 2) + "╯"))


def print_ok(msg: str) -> None:
    print(f"  {c_ok('✔')} {msg}")


def print_warn(msg: str) -> None:
    print(f"  {c_warn('⚠')} {c_warn(msg)}")


def print_err(msg: str) -> None:
    print(f"  {c_err('✖')} {c_err(msg)}", file=sys.stderr)


def print_info(msg: str) -> None:
    print(f"  {c_brand('➜')} {msg}")


def print_step(step_num: int, total: int, title: str) -> None:
    print()
    print(f"  {c_badge(f'PASSO {step_num}/{total}')}  {c_title(title)}")
    print(c_dim("  " + "─" * (UI_WIDTH - 4)))


def print_banner(vbox: "VBoxClient") -> None:
    logo = [
        c_brand("        __                 __      __  "),
        c_brand(" _  __ / /  ___  __ __    / /___ _/ /  "),
        c_accent("| |/ // _ \\/ _ \\ \\ \\ /   / // _ `/ _ \\ "),
        c_accent("|___//_.__/\\___//_\\_\\   /_/ \\_,_/_.__/ "),
        "",
        c_dim("Automação VirtualBox · ISOs, Unattended, Linked Clones, SSH & Snapshots"),
    ]
    print()
    print_panel("v2.0", logo, border_fn=c_accent)

    distros_count = len(load_distros())
    templates_count = len(load_templates())
    isos_count = len(list(ISOS_DIR.glob("*.iso"))) if ISOS_DIR.is_dir() else 0

    if vbox.dry_run:
        status_line = (
            f"  {c_warn('● SIMULAÇÃO (--dry-run)')}   "
            f"{c_dim('│')}   {c_brand('◆')} {templates_count} template(s)   "
            f"{c_dim('│')}   {c_brand('▣')} {distros_count} distros   "
            f"{c_dim('│')}   {c_brand('◎')} {isos_count} ISO(s)"
        )
    else:
        try:
            all_vms = vbox.list_vms()
            run_vms = vbox.list_vms(running_only=True)
            vm_badge = c_ok(f"● {len(run_vms)} ligada(s)") if run_vms else c_dim("○ 0 ligadas")
            status_line = (
                f"  {c_title(str(len(all_vms)))} VM(s) ({vm_badge})   "
                f"{c_dim('│')}   {c_brand('◆')} {templates_count} template(s)   "
                f"{c_dim('│')}   {c_brand('▣')} {distros_count} distros   "
                f"{c_dim('│')}   {c_brand('◎')} {isos_count} ISO(s)"
            )
        except LabError:
            status_line = f"  {c_warn('⚠ VirtualBox não acessível no momento')}"
    print(status_line)
    print()


def pause_if_tty() -> None:
    if sys.stdout.isatty():
        input(c_dim("\n  Pressione Enter para voltar ao menu..."))


# ---------------------------------------------------------------------------
# Wrapper VBoxManage
# ---------------------------------------------------------------------------


def resolve_vboxmanage(explicit_path: str | None = None) -> str:
    """Localiza o executável VBoxManage no PATH ou em caminhos padrão."""
    candidates: list[str] = []

    if explicit_path:
        candidates.append(explicit_path)

    env_path = os.environ.get("VBOXMANAGE_PATH")
    if env_path:
        candidates.append(env_path)

    found = shutil.which("VBoxManage") or shutil.which("VBoxManage.exe")
    if found:
        candidates.append(found)

    if os.name == "nt":
        msi_dir = os.environ.get("VBOX_MSI_INSTALL_PATH")
        if msi_dir:
            candidates.append(str(Path(msi_dir) / "VBoxManage.exe"))
        candidates.extend(
            [
                r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe",
                r"C:\Program Files (x86)\Oracle\VirtualBox\VBoxManage.exe",
            ]
        )

    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate

    raise LabError(
        "VBoxManage não encontrado. Instale o VirtualBox, adicione-o ao PATH "
        "ou use --vboxmanage / variável VBOXMANAGE_PATH."
    )


class VBoxClient:
    """Wrapper minimalista em torno do VBoxManage."""

    def __init__(self, vboxmanage_path: str | None = None, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self._explicit_path = vboxmanage_path
        self._bin: str | None = None

    @property
    def binary(self) -> str:
        if self._bin is None:
            if self.dry_run:
                try:
                    self._bin = resolve_vboxmanage(self._explicit_path)
                except LabError:
                    self._bin = "VBoxManage"
            else:
                self._bin = resolve_vboxmanage(self._explicit_path)
        return self._bin

    def run(
        self,
        args: list[str],
        *,
        capture: bool = False,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [self.binary, *args]
        printable = " ".join(shlex.quote(part) for part in cmd)

        if self.dry_run:
            print(f"  {c_dim('[dry-run]')} {c_dim(printable)}")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        result = subprocess.run(
            cmd,
            text=True,
            capture_output=capture,
            check=False,
        )

        if check and result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            msg = f"Falha ao executar VBoxManage (código {result.returncode})"
            if err:
                msg = f"{msg}:\n{err}"
            raise LabError(msg)

        return result

    def list_vms(self, running_only: bool = False) -> list[tuple[str, str]]:
        target = "runningvms" if running_only else "vms"
        res = self.run(["list", target], capture=True)
        return parse_vm_list(res.stdout)

    def list_snapshots(self, vm_name: str) -> list[str]:
        res = self.run(["snapshot", vm_name, "list", "--machinereadable"], capture=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            return []
        names: list[str] = []
        for line in res.stdout.splitlines():
            if line.startswith("SnapshotName"):
                _, value = line.split("=", 1)
                names.append(value.strip().strip('"'))
        return names

    def get_vm_info(self, vm_name: str) -> dict[str, str]:
        res = self.run(["showvminfo", vm_name, "--machinereadable"], capture=True)
        return parse_machinereadable(res.stdout)

    def get_vm_dir(self, vm_name: str) -> Path:
        if self.dry_run:
            return Path(f"<VBOX_VM_DIR>/{vm_name}")
        info = self.get_vm_info(vm_name)
        cfg_file = info.get("CfgFile")
        if not cfg_file:
            raise LabError(f"Não foi possível localizar o diretório da VM '{vm_name}'.")
        return Path(cfg_file).parent

    def get_vm_ssh_port(self, vm_name: str) -> int | None:
        if self.dry_run:
            return 2222
        info = self.get_vm_info(vm_name)
        for key, value in info.items():
            if not key.startswith("Forwarding("):
                continue
            # Formato: "ssh,tcp,127.0.0.1,2222,,22"
            parts = value.split(",")
            if len(parts) >= 6:
                rule_name = parts[0].strip().lower()
                host_port = parts[3].strip()
                guest_port = parts[5].strip()
                if (rule_name == "ssh" or guest_port == "22") and host_port.isdigit():
                    return int(host_port)
        return None


# ---------------------------------------------------------------------------
# Leitura/escrita de configurações e utilitários
# ---------------------------------------------------------------------------


def load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise LabError(f"Arquivo não encontrado: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LabError(f"JSON inválido em {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LabError(f"Esperado um objeto JSON em {path}.")
    return data


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_templates() -> dict[str, dict[str, Any]]:
    if not TEMPLATES_FILE.is_file():
        return {}
    raw = load_json(TEMPLATES_FILE)
    templates: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict) or "vm_name" not in value or "snapshot" not in value:
            raise LabError(
                f"Template '{key}' inválido em {TEMPLATES_FILE.name}: "
                "os campos 'vm_name' e 'snapshot' são obrigatórios."
            )
        templates[key] = value
    return templates


def load_distros() -> dict[str, dict[str, Any]]:
    if not DISTROS_FILE.is_file():
        return {}
    return load_json(DISTROS_FILE)


def list_config_files() -> list[Path]:
    if not CONFIGS_DIR.is_dir():
        return []
    return sorted(CONFIGS_DIR.glob("*.json"))


def list_post_install_scripts() -> list[Path]:
    if not SCRIPTS_DIR.is_dir():
        return []
    return sorted(SCRIPTS_DIR.glob("*.sh"))


def load_config(config_name: str) -> dict[str, Any]:
    path = Path(config_name)
    if not path.is_file():
        filename = config_name if config_name.endswith(".json") else f"{config_name}.json"
        path = CONFIGS_DIR / filename
    return load_json(path)


def parse_vm_list(output: str) -> list[tuple[str, str]]:
    vms: list[tuple[str, str]] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or not line.startswith('"'):
            continue
        end_quote = line.rfind('"')
        if end_quote <= 0:
            continue
        name = line[1:end_quote]
        uuid = line[end_quote + 1 :].strip().strip("{}")
        vms.append((name, uuid))
    return vms


def parse_machinereadable(output: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in output.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        info[key.strip().strip('"')] = value.strip().strip('"')
    return info


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) != 0


def find_free_port(start: int = 2222, limit: int = 2400, reserved: set[int] | None = None) -> int:
    skip = reserved or set()
    for port in range(start, limit):
        if port not in skip and is_port_free(port):
            return port
    return start


def suggest_vm_name(prefix: str, existing_names: set[str]) -> str:
    for idx in range(1, 100):
        candidate = f"{prefix}-{idx:02d}"
        if candidate not in existing_names:
            return candidate
    return f"{prefix}-vm"


def build_network_args(networks: list[dict[str, Any]]) -> list[str]:
    args: list[str] = []
    for net in networks:
        slot = int(net.get("slot", 1))
        net_type = str(net.get("type", "nat")).lower()
        args.extend([f"--nic{slot}", net_type])

        adapter = net.get("adapter")
        if net_type == "hostonly" and adapter:
            args.extend([f"--hostonlyadapter{slot}", str(adapter)])
        elif net_type == "bridged" and adapter:
            args.extend([f"--bridgeadapter{slot}", str(adapter)])
        elif net_type == "intnet" and adapter:
            args.extend([f"--intnet{slot}", str(adapter)])
        elif net_type == "natnetwork" and adapter:
            args.extend([f"--nat-network{slot}", str(adapter)])
    return args


def build_port_forward_args(
    port_forwards: list[dict[str, Any]],
    ssh_port_override: int | None = None,
) -> list[str]:
    args: list[str] = []
    ssh_applied = False

    for rule in port_forwards:
        slot = int(rule.get("slot", 1))
        name = str(rule.get("name", "rule"))
        protocol = str(rule.get("protocol", "tcp")).lower()
        host_ip = str(rule.get("host_ip", "127.0.0.1"))
        host_port = int(rule["host_port"])
        guest_port = int(rule["guest_port"])

        if ssh_port_override is not None and (name.lower() == "ssh" or guest_port == 22):
            host_port = ssh_port_override
            ssh_applied = True

        spec = f"{name},{protocol},{host_ip},{host_port},,{guest_port}"
        args.extend([f"--natpf{slot}", spec])

    if ssh_port_override is not None and not ssh_applied:
        spec = f"ssh,tcp,127.0.0.1,{ssh_port_override},,22"
        args.extend(["--natpf1", spec])

    return args


# ---------------------------------------------------------------------------
# Download de ISOs + Validação SHA256 (stdlib)
# ---------------------------------------------------------------------------


def _version_sort_key(filename: str) -> list[int | str]:
    parts = re.split(r"(\d+)", filename)
    return [int(p) if p.isdigit() else p for p in parts]


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def resolve_distro_iso(distro: dict[str, Any], *, dry_run: bool = False) -> tuple[str, str, str | None]:
    """Resolve (iso_url, filename, sha256_url) para uma distro do catálogo."""
    if distro.get("iso_url"):
        url = str(distro["iso_url"])
        filename = str(distro.get("iso_filename") or Path(urllib.parse.urlparse(url).path).name)
        sha_url = str(distro["sha256_url"]) if distro.get("sha256_url") else None
        return url, filename, sha_url

    index_url = distro.get("iso_index_url")
    pattern = distro.get("iso_pattern")
    if not index_url or not pattern:
        raise LabError("Distro sem URL de ISO configurada em distros.json.")

    if dry_run:
        placeholder = f"{distro.get('default_vm_name', 'distro')}.iso"
        sha_url = None
        if distro.get("sha256_index_file"):
            sha_url = urllib.parse.urljoin(str(index_url), str(distro["sha256_index_file"]))
        elif distro.get("sha256_suffix"):
            sha_url = f"{index_url}{placeholder}{distro['sha256_suffix']}"
        return f"{index_url}<auto:{pattern}>", placeholder, sha_url

    print_info(f"Consultando versão mais recente em {c_dim(str(index_url))}...")
    req = urllib.request.Request(str(index_url), headers={"User-Agent": "vbox-lab/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except urllib.error.URLError as exc:
        raise LabError(f"Não foi possível consultar {index_url}: {exc}") from exc

    matches = sorted(set(re.findall(str(pattern), html)), key=_version_sort_key)
    if not matches:
        raise LabError(
            f"Nenhuma ISO correspondente ao padrão '{pattern}' foi encontrada em {index_url}."
        )

    filename = matches[-1]
    url = urllib.parse.urljoin(str(index_url), filename)
    sha_url = None
    if distro.get("sha256_index_file"):
        sha_url = urllib.parse.urljoin(str(index_url), str(distro["sha256_index_file"]))
    elif distro.get("sha256_suffix"):
        sha_url = f"{url}{distro['sha256_suffix']}"
    return url, filename, sha_url


def verify_iso_sha256(iso_path: Path, sha256_url: str | None, *, dry_run: bool = False) -> None:
    if not sha256_url:
        return
    if dry_run:
        print(f"  {c_dim('[dry-run]')} Validaria SHA256 em: {c_dim(sha256_url)}")
        return

    print_info(f"Verificando integridade SHA256 de {c_title(iso_path.name)}...")
    req = urllib.request.Request(sha256_url, headers={"User-Agent": "vbox-lab/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
    except urllib.error.URLError as exc:
        print_warn(f"Não foi possível baixar o checksum ({exc}). Seguindo sem validação SHA256.")
        return

    expected: str | None = None
    all_hashes: list[str] = []
    for line in text.splitlines():
        m = re.search(r"\b([a-fA-F0-9]{64})\b", line)
        if not m:
            continue
        digest = m.group(1).lower()
        all_hashes.append(digest)
        if iso_path.name in line:
            expected = digest
            break

    if expected is None and len(all_hashes) == 1:
        expected = all_hashes[0]

    if not expected:
        print_warn(f"Hash de '{iso_path.name}' não encontrado no arquivo de checksums.")
        return

    actual = compute_sha256(iso_path)
    if actual != expected:
        raise LabError(
            f"Falha na verificação SHA256 de '{iso_path.name}'!\n"
            f"  Esperado : {expected}\n"
            f"  Calculado: {actual}\n"
            "Apague a ISO corrompida na opção [5] Gerenciar ISOs e baixe novamente."
        )
    print_ok(f"Integridade SHA256 confirmada ({c_dim(actual[:16] + '...')})")


def _render_progress_bar(downloaded: int, total: int, width: int = 30) -> str:
    dl_mb = downloaded / (1024 * 1024)
    if total > 0:
        tot_mb = total / (1024 * 1024)
        ratio = min(1.0, downloaded / total)
        filled = int(width * ratio)
        bar = c_brand("█" * filled) + c_dim("░" * (width - filled))
        return f"  [{bar}] {c_title(f'{ratio * 100:5.1f}%')}  {c_dim(f'{dl_mb:6.1f} / {tot_mb:6.1f} MB')}"
    return f"  {c_brand('⬇')} Baixando... {c_title(f'{dl_mb:6.1f} MB')}"


def download_iso(
    url: str,
    filename: str,
    *,
    sha256_url: str | None = None,
    verify_checksum: bool = True,
    dry_run: bool = False,
) -> Path:
    """Baixa uma ISO para vbox-lab/isos/ com barra de progresso e validação SHA256."""
    target = ISOS_DIR / filename

    if target.is_file() and target.stat().st_size > 0:
        size_mb = target.stat().st_size / (1024 * 1024)
        print_ok(f"ISO já disponível localmente: {c_title(target.name)} {c_dim(f'({size_mb:.1f} MB)')}")
        return target

    if dry_run:
        print(f"  {c_dim('[dry-run]')} Baixaria ISO: {c_dim(url)} -> {c_dim(str(target))}")
        if verify_checksum and sha256_url:
            verify_iso_sha256(target, sha256_url, dry_run=True)
        return target

    ISOS_DIR.mkdir(parents=True, exist_ok=True)
    part_file = target.with_name(f"{target.name}.part")

    print()
    print_panel(
        "Download de ISO",
        [
            f"Arquivo : {c_title(filename)}",
            f"Origem  : {c_dim(url)}",
            f"Destino : {c_dim(str(target))}",
        ],
    )

    req = urllib.request.Request(url, headers={"User-Agent": "vbox-lab/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, part_file.open("wb") as out:
            total_hdr = resp.headers.get("Content-Length")
            total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
            downloaded = 0
            chunk_size = 1024 * 512

            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                print("\r" + _render_progress_bar(downloaded, total), end="", flush=True)

        print()
        part_file.replace(target)
        print_ok(f"Download concluído: {c_title(target.name)}")
    except (urllib.error.URLError, OSError) as exc:
        if part_file.exists():
            part_file.unlink(missing_ok=True)
        raise LabError(f"Erro ao baixar ISO: {exc}") from exc
    except KeyboardInterrupt:
        if part_file.exists():
            part_file.unlink(missing_ok=True)
        raise

    if verify_checksum and sha256_url:
        verify_iso_sha256(target, sha256_url, dry_run=False)

    return target


# ---------------------------------------------------------------------------
# SSH & Provisionamento (post_install)
# ---------------------------------------------------------------------------


def _ssh_base_opts() -> list[str]:
    null_dev = "NUL" if os.name == "nt" else "/dev/null"
    return [
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        f"UserKnownHostsFile={null_dev}",
        "-o",
        "ConnectTimeout=10",
    ]


def open_ssh(
    vbox: VBoxClient,
    vm_name: str,
    *,
    user: str = "lab",
    port: int | None = None,
    host: str = "127.0.0.1",
) -> None:
    ssh_bin = shutil.which("ssh") or ("ssh" if vbox.dry_run else None)
    if not ssh_bin:
        raise LabError("Cliente 'ssh' não encontrado no PATH. Ative o OpenSSH Client no Windows.")

    resolved_port = port if port is not None else vbox.get_vm_ssh_port(vm_name)
    if resolved_port is None:
        raise LabError(
            f"Não foi encontrada regra de port-forward SSH (porta 22) na VM '{vm_name}'. "
            "Informe a porta com --port."
        )

    cmd = [ssh_bin, *_ssh_base_opts(), "-p", str(resolved_port), f"{user}@{host}"]
    if vbox.dry_run:
        print(f"  {c_dim('[dry-run]')} {c_dim(' '.join(shlex.quote(p) for p in cmd))}")
        return

    print_info(f"Conectando via SSH em {c_title(vm_name)} ({c_brand(f'{user}@{host}:{resolved_port}')})...")
    subprocess.run(cmd, check=False)


def provision_vm(
    vbox: VBoxClient,
    vm_name: str,
    script_path: Path,
    *,
    user: str = "lab",
    port: int | None = None,
    host: str = "127.0.0.1",
) -> None:
    if not script_path.is_file():
        raise LabError(f"Script de provisionamento não encontrado: {script_path}")

    ssh_bin = shutil.which("ssh") or ("ssh" if vbox.dry_run else None)
    scp_bin = shutil.which("scp") or ("scp" if vbox.dry_run else None)
    if not ssh_bin or not scp_bin:
        raise LabError("Comandos 'ssh' e 'scp' não encontrados no PATH.")

    resolved_port = port if port is not None else vbox.get_vm_ssh_port(vm_name)
    if resolved_port is None:
        raise LabError(
            f"Não foi encontrada regra de port-forward SSH na VM '{vm_name}'. Informe --port."
        )

    remote_path = f"/tmp/{script_path.name}"
    scp_cmd = [scp_bin, *_ssh_base_opts(), "-P", str(resolved_port), str(script_path), f"{user}@{host}:{remote_path}"]
    ssh_cmd = [
        ssh_bin,
        *_ssh_base_opts(),
        "-t",
        "-p",
        str(resolved_port),
        f"{user}@{host}",
        f"chmod +x {remote_path} && bash {remote_path}",
    ]

    print_info(f"Enviando {c_title(script_path.name)} para {c_title(vm_name)} ({user}@{host}:{resolved_port})...")
    if vbox.dry_run:
        print(f"  {c_dim('[dry-run]')} {c_dim(' '.join(shlex.quote(p) for p in scp_cmd))}")
        print(f"  {c_dim('[dry-run]')} {c_dim(' '.join(shlex.quote(p) for p in ssh_cmd))}")
        print_ok("Provisionamento simulado com sucesso.")
        return

    res_scp = subprocess.run(scp_cmd, check=False)
    if res_scp.returncode != 0:
        raise LabError(f"Falha ao copiar script via scp (código {res_scp.returncode}). Verifique se a VM está ligada e com SSH ativo.")

    print_info(f"Executando {c_title(script_path.name)} na VM...")
    res_ssh = subprocess.run(ssh_cmd, check=False)
    if res_ssh.returncode != 0:
        raise LabError(f"Script retornou erro (código {res_ssh.returncode}).")
    print_ok(f"Provisionamento '{script_path.name}' concluído em '{vm_name}'!")


# ---------------------------------------------------------------------------
# Helpers de entrada interativa
# ---------------------------------------------------------------------------


def ask_text(prompt: str, default: str | None = None) -> str:
    suffix = f" {c_dim(f'[{default}]')}" if default else ""
    value = input(f"  {c_brand('›')} {prompt}{suffix}: ").strip()
    return value or (default or "")


def ask_secret(prompt: str, default: str) -> str:
    if not sys.stdin.isatty():
        return ask_text(prompt, default=default)
    raw = getpass.getpass(f"  {c_brand('›')} {prompt} {c_dim(f'[{default}]')}: ").strip()
    return raw or default


def ask_int(prompt: str, default: int, *, min_val: int = 1) -> int:
    raw = ask_text(prompt, default=str(default))
    return int(raw) if raw.isdigit() and int(raw) >= min_val else default


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = "S/n" if default else "s/N"
    answer = input(f"  {c_brand('?')} {prompt} {c_dim(f'[{hint}]')}: ").strip().lower()
    if not answer:
        return default
    return answer in {"s", "sim", "y", "yes"}


def ask_choice(
    title: str,
    options: list[tuple[str, str]],
    *,
    allow_cancel: bool = True,
    cancel_label: str = "Voltar / Cancelar",
    boxed: bool = True,
) -> int | None:
    """Exibe opções numeradas estilizadas e retorna o índice escolhido (ou None)."""
    max_label = max((visible_len(lbl) for lbl, _ in options), default=20)
    col_width = min(max_label + 2, 42)

    lines: list[str] = []
    for idx, (label, detail) in enumerate(options, start=1):
        num = c_brand(f"[{idx}]")
        if detail:
            lines.append(f"{num} {pad_right(c_title(label), col_width)} {c_dim(detail)}")
        else:
            lines.append(f"{num} {c_title(label)}")

    if allow_cancel:
        lines.append(c_dim("─" * (UI_WIDTH - 6)))
        lines.append(f"{c_dim('[0]')} {c_dim(cancel_label)}")

    if boxed:
        print_panel(title, lines)
    else:
        if title:
            print_rule(title)
        for line in lines:
            print(f"  {line}")

    while True:
        raw = input(f"\n  {c_brand('➜')} Escolha uma opção: ").strip()
        if allow_cancel and raw in {"0", "q", "sair"}:
            return None
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(options):
                return num - 1
        print_warn("Opção inválida. Digite apenas o número correspondente.")


# ---------------------------------------------------------------------------
# Operações principais (compartilhadas entre CLI e Modo Interativo)
# ---------------------------------------------------------------------------


def create_base_vm(
    vbox: VBoxClient,
    *,
    name: str,
    ostype: str,
    iso_path: Path,
    cpus: int = 2,
    memory_mb: int = 2048,
    disk_gb: int = 20,
    group: str = "/vbox-lab/templates",
    start: bool = True,
    unattended: bool = False,
    user: str = "lab",
    password: str = "lab123",
    timezone: str = "America/Sao_Paulo",
) -> None:
    if not vbox.dry_run:
        existing = {vm for vm, _ in vbox.list_vms()}
        if name in existing:
            raise LabError(f"Já existe uma VM chamada '{name}' no VirtualBox. Escolha outro nome.")
        if not iso_path.is_file():
            raise LabError(f"Arquivo ISO não encontrado: {iso_path}")

    mode_tag = "Unattended (automática)" if unattended else "Interativa (ISO)"
    print()
    print_info(
        f"Montando VM base {c_title(name)} "
        f"{c_dim(f'({ostype} · {cpus} vCPU · {memory_mb} MB RAM · {disk_gb} GB · {mode_tag})')}..."
    )

    create_cmd = ["createvm", "--name", name, "--ostype", ostype, "--register"]
    if group:
        create_cmd.extend(["--groups", group])
    vbox.run(create_cmd)

    vbox.run(
        [
            "modifyvm",
            name,
            "--cpus",
            str(cpus),
            "--memory",
            str(memory_mb),
            "--vram",
            "16",
            "--nic1",
            "nat",
            "--graphicscontroller",
            "vmsvga",
            "--boot1",
            "dvd",
            "--boot2",
            "disk",
            "--boot3",
            "none",
            "--boot4",
            "none",
        ]
    )

    vm_dir = vbox.get_vm_dir(name)
    vdi_path = vm_dir / f"{name}.vdi"

    vbox.run(["createmedium", "disk", "--filename", str(vdi_path), "--size", str(disk_gb * 1024)])
    vbox.run(["storagectl", name, "--name", "SATA", "--add", "sata", "--controller", "IntelAhci"])
    vbox.run(
        [
            "storageattach",
            name,
            "--storagectl",
            "SATA",
            "--port",
            "0",
            "--device",
            "0",
            "--type",
            "hdd",
            "--medium",
            str(vdi_path),
        ]
    )

    vbox.run(["storagectl", name, "--name", "IDE", "--add", "ide"])

    if unattended:
        safe_host = re.sub(r"[^a-zA-Z0-9-]", "-", name).strip("-") or "vbox-lab"
        print_info(f"Configurando instalação automática (usuário: {c_title(user)}, hostname: {safe_host}.local)...")
        vbox.run(
            [
                "unattended",
                "install",
                name,
                f"--iso={iso_path}",
                f"--user={user}",
                f"--password={password}",
                f"--full-user-name={user}",
                f"--hostname={safe_host}.local",
                f"--time-zone={timezone}",
            ]
        )
        print_ok(f"Instalação automática configurada para {c_title(name)}!")
    else:
        vbox.run(
            [
                "storageattach",
                name,
                "--storagectl",
                "IDE",
                "--port",
                "0",
                "--device",
                "0",
                "--type",
                "dvddrive",
                "--medium",
                str(iso_path),
            ]
        )
        print_ok(f"VM base {c_title(name)} criada com ISO {c_title(iso_path.name)} anexada!")

    if start:
        print_info(f"Abrindo {c_title(name)} em modo gráfico...")
        vbox.run(["startvm", name, "--type", "gui"])
        print_ok(f"VM {c_title(name)} iniciada!")

    print()
    steps = (
        [
            "1. Aguarde a instalação automática terminar (não precisa clicar em nada).",
            f"   Credenciais configuradas: usuário '{user}' / senha informada.",
            "2. Quando concluir, desligue a VM.",
            f"3. Volte aqui e escolha {c_brand('[4] Finalizar / Cadastrar Template')}.",
        ]
        if unattended
        else [
            "1. Conclua a instalação do sistema na janela do VirtualBox.",
            "2. Desligue a VM ao finalizar.",
            f"3. Volte aqui e escolha {c_brand('[4] Finalizar / Cadastrar Template')}.",
        ]
    )
    print_panel("Próximo passo", steps)


def create_vm(
    vbox: VBoxClient,
    *,
    name: str,
    template_alias: str,
    config_name: str = "dev",
    cpus: int | None = None,
    memory_mb: int | None = None,
    ssh_port: int | None = None,
    start: bool = False,
    gui: bool = False,
) -> None:
    templates = load_templates()
    if template_alias not in templates:
        available = ", ".join(sorted(templates)) or "(nenhum)"
        raise LabError(f"Template '{template_alias}' não encontrado. Disponíveis: {available}")

    tpl = templates[template_alias]
    cfg = load_config(config_name)

    if not vbox.dry_run:
        existing_vms = {vm for vm, _ in vbox.list_vms()}
        if tpl["vm_name"] not in existing_vms:
            raise LabError(
                f"A VM base '{tpl['vm_name']}' (template '{template_alias}') não existe no seu VirtualBox.\n"
                "Use a opção [1] para criar uma VM base por ISO ou [4] para cadastrar uma VM existente."
            )

        snapshots = vbox.list_snapshots(tpl["vm_name"])
        if tpl["snapshot"] not in snapshots:
            raise LabError(
                f"O snapshot '{tpl['snapshot']}' não foi encontrado na VM '{tpl['vm_name']}'.\n"
                f"Crie o snapshot com: lab snapshot \"{tpl['vm_name']}\" \"{tpl['snapshot']}\""
            )

    final_cpus = cpus if cpus is not None else cfg.get("cpus")
    final_memory = memory_mb if memory_mb is not None else cfg.get("memory_mb")
    vram_mb = cfg.get("vram_mb")
    group = cfg.get("group")

    snap_label = f"(snapshot: {tpl['snapshot']})"
    print()
    print_info(
        f"Clonando {c_title(name)} a partir de {c_brand(tpl['vm_name'])} "
        f"{c_dim(snap_label)}..."
    )

    clone_cmd = [
        "clonevm",
        tpl["vm_name"],
        "--snapshot",
        tpl["snapshot"],
        "--name",
        name,
        "--options",
        "link",
        "--register",
    ]
    if group:
        clone_cmd.extend(["--groups", str(group)])

    vbox.run(clone_cmd)

    modify_cmd: list[str] = ["modifyvm", name]
    if final_cpus is not None:
        modify_cmd.extend(["--cpus", str(final_cpus)])
    if final_memory is not None:
        modify_cmd.extend(["--memory", str(final_memory)])
    if vram_mb is not None:
        modify_cmd.extend(["--vram", str(vram_mb)])

    networks = cfg.get("networks", [])
    if networks:
        modify_cmd.extend(build_network_args(networks))

    port_forwards = cfg.get("port_forwards", [])
    if port_forwards or ssh_port is not None:
        modify_cmd.extend(build_port_forward_args(port_forwards, ssh_port_override=ssh_port))

    if len(modify_cmd) > 2:
        vbox.run(modify_cmd)

    print_ok(f"Linked Clone {c_title(name)} criado com sucesso!")
    if ssh_port is not None:
        print(f"    {c_dim('SSH:')} {c_brand(f'ssh usuario@127.0.0.1 -p {ssh_port}')}")

    if start:
        start_type = "gui" if gui else str(cfg.get("start_type", "headless"))
        print_info(f"Iniciando {c_title(name)} em modo {start_type}...")
        vbox.run(["startvm", name, "--type", start_type])
        print_ok(f"VM {c_title(name)} ligada!")


def create_batch_vms(
    vbox: VBoxClient,
    *,
    prefix: str,
    count: int,
    template_alias: str,
    config_name: str = "dev",
    cpus: int | None = None,
    memory_mb: int | None = None,
    start_ssh_port: int = 2222,
    start: bool = False,
    gui: bool = False,
) -> None:
    if count < 1:
        raise LabError("A quantidade de VMs deve ser pelo menos 1.")

    cfg = load_config(config_name)
    uses_ssh = bool(cfg.get("port_forwards"))
    existing = set() if vbox.dry_run else {n for n, _ in vbox.list_vms()}
    reserved_ports: set[int] = set()
    created: list[tuple[str, int | None]] = []

    for _ in range(count):
        vm_name = suggest_vm_name(prefix, existing)
        existing.add(vm_name)

        ssh_port: int | None = None
        if uses_ssh:
            ssh_port = find_free_port(start_ssh_port, reserved=reserved_ports)
            reserved_ports.add(ssh_port)

        create_vm(
            vbox,
            name=vm_name,
            template_alias=template_alias,
            config_name=config_name,
            cpus=cpus,
            memory_mb=memory_mb,
            ssh_port=ssh_port,
            start=start,
            gui=gui,
        )
        created.append((vm_name, ssh_port))

    print()
    lines = [
        f"{pad_right(c_ok(n), 22)} "
        + (c_brand(f"ssh usuario@127.0.0.1 -p {p}") if p else c_dim("rede isolada (sem port-forward)"))
        for n, p in created
    ]
    print_panel(f"Lote concluído ({len(created)} VMs criadas)", lines)


def print_vm_status_list(vbox: VBoxClient, running_only: bool = False) -> list[tuple[str, str, bool]]:
    vms = vbox.list_vms(running_only=running_only)
    running_names = {name for name, _ in vbox.list_vms(running_only=True)} if not running_only else {n for n, _ in vms}
    result = [(name, uuid, name in running_names) for name, uuid in vms]

    if not result:
        label = "em execução" if running_only else "cadastrada no VirtualBox"
        print(f"  {c_dim(f'Nenhuma VM {label}.')}")
        return []

    lines: list[str] = []
    for name, uuid, is_running in result:
        badge = c_ok("● LIGADA   ") if is_running else c_dim("○ desligada")
        lines.append(f"{badge}  {pad_right(c_title(name), 26)} {c_dim(uuid)}")

    title = "VMs em execução" if running_only else "VMs no VirtualBox"
    print_panel(title, lines)
    return result


# ---------------------------------------------------------------------------
# Assistentes Interativos (Menu Principal)
# ---------------------------------------------------------------------------


def _pick_local_iso() -> Path | None:
    local_isos = sorted(ISOS_DIR.glob("*.iso")) if ISOS_DIR.is_dir() else []
    if local_isos:
        options = [(p.name, f"{p.stat().st_size / (1024 * 1024):.1f} MB em isos/") for p in local_isos]
        options.append(("Informar outro arquivo .iso no PC", "arraste ou cole o caminho"))
        idx = ask_choice("ISOs locais encontradas", options)
        if idx is None:
            return None
        if idx < len(local_isos):
            return local_isos[idx]

    raw = ask_text("Caminho do arquivo .iso (pode arrastar o arquivo aqui)")
    cleaned = raw.strip().strip('"').strip("'")
    if not cleaned:
        return None
    path = Path(cleaned)
    if not path.is_file():
        raise LabError(f"Arquivo ISO não encontrado: {path}")
    return path


def wizard_create_base_vm(vbox: VBoxClient) -> None:
    distros = load_distros()
    distro_keys = list(distros.keys())

    options = [
        (
            distros[k]["name"],
            f"{distros[k]['cpus']} vCPU · {distros[k]['memory_mb']} MB · {distros[k]['disk_gb']} GB",
        )
        for k in distro_keys
    ]
    options.append(("Outra distro (ISO personalizada)", "ostype + ISO local"))

    print_step(1, 3, "Escolha a distribuição Linux")
    idx = ask_choice("", options, boxed=False)
    if idx is None:
        return

    supports_unattended = True
    if idx < len(distro_keys):
        key = distro_keys[idx]
        distro = distros[key]
        ostype = str(distro["ostype"])
        default_name = str(distro.get("default_vm_name", f"tpl-{key}"))
        default_cpus = int(distro.get("cpus", 2))
        default_mem = int(distro.get("memory_mb", 2048))
        default_disk = int(distro.get("disk_gb", 20))
        supports_unattended = bool(distro.get("unattended", True))

        if distro.get("notes"):
            print()
            print_warn(distro["notes"])

        print_step(2, 3, "Origem da imagem ISO")
        iso_mode = ask_choice(
            "",
            [
                ("Baixar ISO oficial automaticamente", "com barra de progresso + validação SHA256"),
                ("Usar uma ISO que já tenho no PC", "selecionar arquivo local"),
            ],
            boxed=False,
        )
        if iso_mode is None:
            return

        if iso_mode == 0:
            url, filename, sha_url = resolve_distro_iso(distro, dry_run=vbox.dry_run)
            iso_path = download_iso(url, filename, sha256_url=sha_url, dry_run=vbox.dry_run)
        else:
            picked = _pick_local_iso()
            if picked is None:
                return
            iso_path = picked
    else:
        ostype = ask_text("Tipo de SO (Debian_64, OpenSUSE_64, Ubuntu_64, Linux_64)", default="Linux_64")
        default_name = "tpl-linux"
        default_cpus = 2
        default_mem = 2048
        default_disk = 20
        picked = _pick_local_iso()
        if picked is None:
            return
        iso_path = picked

    print_step(3, 3, "Recursos e modo de instalação")
    vm_name = ask_text("Nome da VM base", default=default_name)
    cpus = ask_int("Quantidade de vCPUs", default=default_cpus)
    memory_mb = ask_int("Memória RAM (MB)", default=default_mem)
    disk_gb = ask_int("Tamanho do disco virtual (GB)", default=default_disk)

    unattended = False
    user = "lab"
    password = "lab123"
    if supports_unattended:
        unattended = ask_yes_no(
            "Usar instalação 100% automática (Unattended — sem clicar nas telas)?",
            default=False,
        )
        if unattended:
            user = ask_text("Usuário a criar na VM", default="lab")
            password = ask_secret("Senha do usuário/root", default="lab123")

    start_now = ask_yes_no("Abrir a VM agora para iniciar a instalação?", default=True)

    create_base_vm(
        vbox,
        name=vm_name,
        ostype=ostype,
        iso_path=iso_path,
        cpus=cpus,
        memory_mb=memory_mb,
        disk_gb=disk_gb,
        start=start_now,
        unattended=unattended,
        user=user,
        password=password,
    )


def wizard_create_vm(vbox: VBoxClient) -> None:
    existing_names: set[str] = set()
    if not vbox.dry_run:
        existing_names = {n for n, _ in vbox.list_vms()}

    templates = load_templates()
    valid_keys = [
        key for key, data in templates.items()
        if vbox.dry_run or data["vm_name"] in existing_names
    ]

    if not valid_keys:
        print()
        print_warn("Nenhum template pronto encontrado no seu VirtualBox.")
        next_step = ask_choice(
            "Como deseja criar seu primeiro template?",
            [
                ("Criar VM base do zero (Debian Jessie, openSUSE...)", "baixa ISO e monta a VM"),
                ("Usar uma VM que já existe no VirtualBox", "cria snapshot e cadastra"),
            ],
        )
        if next_step == 0:
            wizard_create_base_vm(vbox)
            return
        if next_step == 1:
            wizard_add_template(vbox)
            templates = load_templates()
            if not vbox.dry_run:
                existing_names = {n for n, _ in vbox.list_vms()}
            valid_keys = [
                key for key, data in templates.items()
                if vbox.dry_run or data["vm_name"] in existing_names
            ]
        if not valid_keys:
            return

    tpl_options = [
        (key, f"VM: {templates[key]['vm_name']} · snapshot: {templates[key]['snapshot']}")
        for key in valid_keys
    ]
    tpl_options.append(("+ Cadastrar outra VM do VirtualBox", "adicionar novo template"))

    print_step(1, 3, "Escolha o template base")
    tpl_idx = ask_choice("", tpl_options, boxed=False)
    if tpl_idx is None:
        return
    if tpl_idx == len(valid_keys):
        wizard_add_template(vbox)
        return wizard_create_vm(vbox)
    template_alias = valid_keys[tpl_idx]

    cfg_files = list_config_files()
    if cfg_files:
        cfg_options = []
        for path in cfg_files:
            cfg = load_json(path)
            cfg_options.append(
                (path.stem, f"{cfg.get('cpus', '-')} vCPU · {cfg.get('memory_mb', '-')} MB — {cfg.get('description', '')}")
            )
        print_step(2, 3, "Escolha o perfil de hardware e rede")
        cfg_idx = ask_choice("", cfg_options, boxed=False)
        if cfg_idx is None:
            return
        config_name = cfg_files[cfg_idx].stem
    else:
        config_name = "dev"

    print_step(3, 3, "Quantidade e detalhes")
    count = ask_int("Quantas VMs deseja criar? (1 = única, 2+ = lote)", default=1)
    start_now = ask_yes_no("Iniciar a(s) VM(s) automaticamente após criar?", default=True)
    use_gui = False
    if start_now:
        use_gui = ask_yes_no("Abrir com janela gráfica (GUI)? (Não = headless)", default=False)

    if count > 1:
        prefix = ask_text("Prefixo dos nomes (ex.: node -> node-01, node-02...)", default=config_name)
        first_port = ask_int("Porta inicial para SSH (sequencial)", default=find_free_port(2222))
        create_batch_vms(
            vbox,
            prefix=prefix,
            count=count,
            template_alias=template_alias,
            config_name=config_name,
            start_ssh_port=first_port,
            start=start_now,
            gui=use_gui,
        )
        return

    default_name = suggest_vm_name(config_name, existing_names)
    cfg = load_config(config_name)
    vm_name = ask_text("Nome da nova VM", default=default_name)
    if not vm_name:
        print_warn("Nome vazio. Operação cancelada.")
        return

    ssh_port: int | None = None
    if cfg.get("port_forwards"):
        default_port = find_free_port(2222)
        ssh_port = ask_int("Porta local para SSH (NAT)", default=default_port)

    create_vm(
        vbox,
        name=vm_name,
        template_alias=template_alias,
        config_name=config_name,
        ssh_port=ssh_port,
        start=start_now,
        gui=use_gui,
    )


def wizard_manage_snapshots(vbox: VBoxClient, vm_name: str, is_running: bool) -> None:
    while True:
        snaps = vbox.list_snapshots(vm_name)
        print()
        if snaps:
            lines = [f"{c_brand('◆')} {c_title(s)}" for s in snaps]
        else:
            lines = [c_dim("Nenhum checkpoint/snapshot nesta VM ainda.")]
        print_panel(f"Checkpoints — {vm_name}", lines)

        action = ask_choice(
            "Ações de Snapshot",
            [
                ("Criar novo checkpoint (snapshot)", "salva o estado atual antes de testar algo"),
                ("Restaurar um checkpoint (rollback)", "volta a VM para um estado anterior"),
                ("Apagar um checkpoint", "remove um snapshot antigo"),
            ],
            boxed=False,
        )
        if action is None:
            return

        if action == 0:
            snap_name = ask_text("Nome do checkpoint", default="antes-teste")
            desc = ask_text("Descrição (opcional)", default="")
            cmd = ["snapshot", vm_name, "take", snap_name]
            if desc:
                cmd.extend(["--description", desc])
            vbox.run(cmd)
            print_ok(f"Checkpoint '{snap_name}' criado!")
        elif action == 1:
            if not snaps:
                print_warn("Não há checkpoints para restaurar.")
                continue
            s_idx = ask_choice("Escolha o checkpoint para restaurar:", [(s, "") for s in snaps])
            if s_idx is None:
                continue
            target_snap = snaps[s_idx]
            if not ask_yes_no(f"Restaurar '{vm_name}' para '{target_snap}'? Alterações recentes serão perdidas.", default=False):
                continue
            if is_running:
                print_info("Desligando VM antes de restaurar...")
                vbox.run(["controlvm", vm_name, "poweroff"], capture=True, check=False)
                is_running = False
            vbox.run(["snapshot", vm_name, "restore", target_snap])
            print_ok(f"VM '{vm_name}' restaurada para '{target_snap}'!")
        elif action == 2:
            if not snaps:
                print_warn("Não há checkpoints para apagar.")
                continue
            s_idx = ask_choice("Escolha o checkpoint para apagar:", [(s, "") for s in snaps])
            if s_idx is None:
                continue
            target_snap = snaps[s_idx]
            if ask_yes_no(f"Apagar checkpoint '{target_snap}'?", default=False):
                vbox.run(["snapshot", vm_name, "delete", target_snap])
                print_ok(f"Checkpoint '{target_snap}' removido.")


def wizard_provision_vm(vbox: VBoxClient, vm_name: str) -> None:
    scripts = list_post_install_scripts()
    if not scripts:
        print_warn(f"Nenhum script .sh encontrado em {SCRIPTS_DIR}.")
        return

    options = [(p.name, f"{p.stat().st_size} bytes") for p in scripts]
    s_idx = ask_choice(f"Escolha o script post_install para '{vm_name}'", options)
    if s_idx is None:
        return

    detected_port = vbox.get_vm_ssh_port(vm_name)
    user = ask_text("Usuário SSH da VM", default="lab")
    port = detected_port if detected_port is not None else ask_int("Porta SSH local da VM", default=2222)
    provision_vm(vbox, vm_name, scripts[s_idx], user=user, port=port)


def wizard_manage_vms(vbox: VBoxClient) -> None:
    vms = vbox.list_vms()
    if not vms:
        print()
        print_warn("Nenhuma VM encontrada no VirtualBox.")
        return

    running_names = {name for name, _ in vbox.list_vms(running_only=True)}
    options = [
        (name, c_ok("● LIGADA") if name in running_names else "○ desligada")
        for name, _ in vms
    ]
    idx = ask_choice("Gerenciar VMs — Selecione uma máquina", options)
    if idx is None:
        return

    vm_name = vms[idx][0]
    is_running = vm_name in running_names
    ssh_port = vbox.get_vm_ssh_port(vm_name)
    ssh_hint = f"porta local {ssh_port}" if ssh_port else "informar porta"

    actions = [
        ("Conectar via SSH (1 clique)", ssh_hint),
        ("Executar script post_install (SSH)", "Debian Jessie, openSUSE, Ubuntu..."),
        ("Checkpoints / Snapshots", "criar, restaurar (rollback) ou apagar"),
        ("Iniciar em segundo plano (headless)", "sem janela"),
        ("Iniciar com tela (GUI)", "abre janela do VirtualBox"),
        ("Desligar graciosamente (ACPI)", "botão de energia"),
        ("Forçar desligamento (Power Off)", "desligamento imediato"),
        ("Ver detalhes da VM", "CPU, RAM, rede e porta SSH"),
        ("Remover VM permanentemente", c_err("apaga discos")),
    ]
    status_tag = "LIGADA" if is_running else "desligada"
    act_idx = ask_choice(f"Ações para '{vm_name}' ({status_tag})", actions)
    if act_idx is None:
        return

    if act_idx == 0:
        user = ask_text("Usuário SSH", default="lab")
        port = ssh_port if ssh_port is not None else ask_int("Porta SSH local", default=2222)
        open_ssh(vbox, vm_name, user=user, port=port)
    elif act_idx == 1:
        wizard_provision_vm(vbox, vm_name)
    elif act_idx == 2:
        wizard_manage_snapshots(vbox, vm_name, is_running)
    elif act_idx == 3:
        vbox.run(["startvm", vm_name, "--type", "headless"])
        print_ok(f"'{vm_name}' iniciada em segundo plano.")
    elif act_idx == 4:
        vbox.run(["startvm", vm_name, "--type", "gui"])
        print_ok(f"'{vm_name}' iniciada com interface gráfica.")
    elif act_idx == 5:
        vbox.run(["controlvm", vm_name, "acpipowerbutton"])
        print_ok(f"Sinal de desligamento enviado para '{vm_name}'.")
    elif act_idx == 6:
        vbox.run(["controlvm", vm_name, "poweroff"])
        print_ok(f"'{vm_name}' desligada.")
    elif act_idx == 7:
        cmd_info(argparse.Namespace(name=vm_name), vbox)
    elif act_idx == 8:
        if ask_yes_no(f"Tem certeza que deseja APAGAR '{vm_name}' e seus discos?", default=False):
            if is_running:
                vbox.run(["controlvm", vm_name, "poweroff"], capture=True, check=False)
            vbox.run(["unregistervm", vm_name, "--delete"])
            print_ok(f"'{vm_name}' removida permanentemente.")
        else:
            print_info("Operação cancelada.")


def wizard_manage_isos() -> None:
    while True:
        isos = sorted(ISOS_DIR.glob("*.iso")) if ISOS_DIR.is_dir() else []
        print()
        if not isos:
            print_panel("Cache de ISOs (isos/)", [c_dim("Nenhuma ISO baixada em vbox-lab/isos/.")])
            return

        total_mb = sum(p.stat().st_size for p in isos) / (1024 * 1024)
        lines = [
            f"{pad_right(c_title(p.name), 48)} {c_dim(f'{p.stat().st_size / (1024 * 1024):7.1f} MB')}"
            for p in isos
        ]
        lines.append(c_dim("─" * (UI_WIDTH - 6)))
        lines.append(f"{pad_right(c_brand('Total ocupado'), 48)} {c_title(f'{total_mb:7.1f} MB')}")
        print_panel("Cache de ISOs (isos/)", lines)

        action = ask_choice(
            "Ações de ISO",
            [
                ("Calcular SHA256 de uma ISO", "verifica integridade do arquivo"),
                ("Apagar uma ISO específica", "libera espaço em disco"),
                ("Limpar TODAS as ISOs do cache", c_err("remove todos os .iso em isos/")),
            ],
            boxed=False,
        )
        if action is None:
            return

        if action == 0:
            i_idx = ask_choice("Escolha a ISO:", [(p.name, "") for p in isos])
            if i_idx is not None:
                print_info(f"Calculando SHA256 de {c_title(isos[i_idx].name)}...")
                digest = compute_sha256(isos[i_idx])
                print_ok(f"SHA256: {c_brand(digest)}")
        elif action == 1:
            i_idx = ask_choice("Escolha a ISO para apagar:", [(p.name, "") for p in isos])
            if i_idx is not None and ask_yes_no(f"Apagar '{isos[i_idx].name}'?", default=False):
                isos[i_idx].unlink(missing_ok=True)
                print_ok(f"ISO '{isos[i_idx].name}' removida.")
        elif action == 2:
            if ask_yes_no(f"Apagar todas as {len(isos)} ISOs ({total_mb:.1f} MB)?", default=False):
                for p in isos:
                    p.unlink(missing_ok=True)
                print_ok("Cache de ISOs limpo.")
                return


def wizard_add_template(vbox: VBoxClient) -> None:
    vms = vbox.list_vms()
    if not vms:
        print()
        print_warn("Nenhuma VM encontrada no VirtualBox para usar como base.")
        print_info("Use a opção [1] do menu para criar uma VM base a partir de uma ISO.")
        return

    options = [(name, uuid) for name, uuid in vms]
    idx = ask_choice("Finalizar / Cadastrar Template — Escolha a VM base", options)
    if idx is None:
        return

    vm_name = vms[idx][0]

    if ask_yes_no("Ejetar mídia ISO (DVD) e definir boot pelo disco? (recomendado após instalar)", default=True):
        vbox.run(
            ["storageattach", vm_name, "--storagectl", "IDE", "--port", "0", "--device", "0", "--type", "dvddrive", "--medium", "emptydrive"],
            capture=True,
            check=False,
        )
        vbox.run(["modifyvm", vm_name, "--boot1", "disk", "--boot2", "none"], capture=True, check=False)
        print_ok("ISO ejetada e boot ajustado para disco.")

    snapshots = vbox.list_snapshots(vm_name)

    if snapshots:
        snap_options = [(s, "snapshot existente") for s in snapshots]
        snap_options.append(("+ Criar um novo snapshot agora", "ex.: clean-base"))
        snap_idx = ask_choice(f"Snapshot base de '{vm_name}'", snap_options)
        if snap_idx is None:
            return
        if snap_idx == len(snapshots):
            snapshot_name = ask_text("Nome do novo snapshot", default="clean-base")
            vbox.run(["snapshot", vm_name, "take", snapshot_name])
            print_ok(f"Snapshot '{snapshot_name}' criado.")
        else:
            snapshot_name = snapshots[snap_idx]
    else:
        print_warn(f"A VM '{vm_name}' ainda não possui snapshots (obrigatório para Linked Clones).")
        if not ask_yes_no("Criar snapshot 'clean-base' agora?", default=True):
            print_info("Operação cancelada.")
            return
        snapshot_name = ask_text("Nome do snapshot", default="clean-base")
        vbox.run(["snapshot", vm_name, "take", snapshot_name])
        print_ok(f"Snapshot '{snapshot_name}' criado.")

    default_alias = vm_name.lower().replace("tpl-", "").replace(" ", "-")
    alias = ask_text("Apelido curto para este template", default=default_alias)
    description = ask_text("Descrição breve", default=f"Template baseado em {vm_name}")

    templates = load_templates()
    templates[alias] = {
        "vm_name": vm_name,
        "snapshot": snapshot_name,
        "description": description,
    }
    save_json(TEMPLATES_FILE, templates)
    print_ok(f"Template {c_title(alias)} salvo em {TEMPLATES_FILE.name}! Pronto para criar Linked Clones.")


def run_interactive_menu(vbox: VBoxClient) -> None:
    while True:
        clear_screen()
        print_banner(vbox)

        choice = ask_choice(
            "Menu Principal",
            [
                ("Criar VM Base (Distro / ISO)", "Debian Jessie, openSUSE, Ubuntu, Unattended"),
                ("Criar Linked Clone (1 ou lote)", "clona template em segundos com portas SSH"),
                ("Gerenciar VMs (SSH / Snapshots)", "ligar, SSH, provisionar, rollback ou apagar"),
                ("Finalizar / Cadastrar Template", "ejeta ISO, cria snapshot e salva no JSON"),
                ("Gerenciar ISOs locais (SHA256)", "ver espaço, validar integridade ou limpar"),
                ("Visão geral do laboratório", "VMs, distros, templates, perfis e scripts"),
            ],
            allow_cancel=True,
            cancel_label="Sair",
        )

        if choice is None:
            print(f"\n  {c_brand('Até mais!')}\n")
            return

        try:
            if choice == 0:
                wizard_create_base_vm(vbox)
            elif choice == 1:
                wizard_create_vm(vbox)
            elif choice == 2:
                wizard_manage_vms(vbox)
            elif choice == 3:
                wizard_add_template(vbox)
            elif choice == 4:
                wizard_manage_isos()
            elif choice == 5:
                print()
                print_vm_status_list(vbox)
                print()
                cmd_distros(argparse.Namespace(), vbox)
                print()
                cmd_templates(argparse.Namespace(), vbox)
                print()
                cmd_configs(argparse.Namespace(), vbox)
                scripts = list_post_install_scripts()
                if scripts:
                    print()
                    print_panel(
                        "Scripts post_install (scripts/post_install/)",
                        [f"{c_brand('▸')} {p.name}" for p in scripts],
                    )
        except LabError as exc:
            print()
            print_err(str(exc))

        pause_if_tty()


# ---------------------------------------------------------------------------
# Subcomandos diretos (CLI)
# ---------------------------------------------------------------------------


def cmd_distros(_args: argparse.Namespace, _vbox: VBoxClient) -> None:
    distros = load_distros()
    if not distros:
        print(f"  {c_dim('Nenhuma distro cadastrada em distros.json.')}")
        return

    lines = [
        f"{pad_right(c_brand(key), 22)} {pad_right(data['name'], 36)} {c_dim(data['ostype'])}"
        for key, data in distros.items()
    ]
    print_panel(f"Catálogo de Distros ({DISTROS_FILE.name})", lines)


def cmd_templates(_args: argparse.Namespace, _vbox: VBoxClient) -> None:
    templates = load_templates()
    if not templates:
        print_panel(f"Templates ({TEMPLATES_FILE.name})", [c_dim("Nenhum template cadastrado ainda.")])
        return

    lines: list[str] = []
    for alias, data in templates.items():
        lines.append(
            f"{pad_right(c_ok(alias), 18)} VM: {pad_right(data['vm_name'], 22)} {c_dim('snap: ' + data['snapshot'])}"
        )
    print_panel(f"Templates ({TEMPLATES_FILE.name})", lines)


def cmd_configs(_args: argparse.Namespace, _vbox: VBoxClient) -> None:
    files = list_config_files()
    if not files:
        print(f"  {c_dim('Nenhum perfil encontrado em configs/.')}")
        return

    lines: list[str] = []
    for file in files:
        cfg = load_json(file)
        spec = f"{cfg.get('cpus', '-')} vCPU · {cfg.get('memory_mb', '-')} MB"
        lines.append(f"{pad_right(c_brand(file.stem), 12)} {pad_right(spec, 20)} {c_dim(cfg.get('description', ''))}")
    print_panel("Perfis de Configuração (configs/)", lines)


def cmd_isos(args: argparse.Namespace, _vbox: VBoxClient) -> None:
    isos = sorted(ISOS_DIR.glob("*.iso")) if ISOS_DIR.is_dir() else []
    if args.clean:
        if not isos:
            print_info("Nenhuma ISO para limpar.")
            return
        for p in isos:
            p.unlink(missing_ok=True)
        print_ok(f"{len(isos)} ISO(s) removida(s) de isos/.")
        return

    if not isos:
        print_panel("Cache de ISOs (isos/)", [c_dim("Nenhuma ISO baixada ainda.")])
        return

    total_mb = sum(p.stat().st_size for p in isos) / (1024 * 1024)
    lines = [
        f"{pad_right(c_title(p.name), 52)} {c_dim(f'{p.stat().st_size / (1024 * 1024):7.1f} MB')}"
        for p in isos
    ]
    lines.append(c_dim("─" * (UI_WIDTH - 6)))
    lines.append(f"{pad_right(c_brand('Total'), 52)} {c_title(f'{total_mb:7.1f} MB')}")
    print_panel("Cache de ISOs (isos/)", lines)


def cmd_create_base(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if not args.distro and not args.iso:
        wizard_create_base_vm(vbox)
        return

    distros = load_distros()
    distro: dict[str, Any] = {}
    if args.distro:
        if args.distro not in distros:
            available = ", ".join(sorted(distros)) or "(nenhuma)"
            raise LabError(f"Distro '{args.distro}' não encontrada. Disponíveis: {available}")
        distro = distros[args.distro]

    ostype = args.ostype or str(distro.get("ostype", "Linux_64"))
    name = args.name or str(distro.get("default_vm_name", "tpl-linux"))
    cpus = args.cpus if args.cpus is not None else int(distro.get("cpus", 2))
    memory_mb = args.memory if args.memory is not None else int(distro.get("memory_mb", 2048))
    disk_gb = args.disk if args.disk is not None else int(distro.get("disk_gb", 20))

    if args.iso:
        iso_path = Path(args.iso)
    else:
        url, filename, sha_url = resolve_distro_iso(distro, dry_run=vbox.dry_run)
        iso_path = download_iso(
            url,
            filename,
            sha256_url=sha_url,
            verify_checksum=not args.no_verify,
            dry_run=vbox.dry_run,
        )

    create_base_vm(
        vbox,
        name=name,
        ostype=ostype,
        iso_path=iso_path,
        cpus=cpus,
        memory_mb=memory_mb,
        disk_gb=disk_gb,
        start=not args.no_start,
        unattended=args.unattended,
        user=args.user,
        password=args.password,
        timezone=args.timezone,
    )


def cmd_create(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if not args.name or not args.template:
        wizard_create_vm(vbox)
        return

    create_vm(
        vbox,
        name=args.name,
        template_alias=args.template,
        config_name=args.config,
        cpus=args.cpus,
        memory_mb=args.memory,
        ssh_port=args.ssh_port,
        start=args.start,
        gui=args.gui,
    )


def cmd_batch(args: argparse.Namespace, vbox: VBoxClient) -> None:
    create_batch_vms(
        vbox,
        prefix=args.prefix,
        count=args.count,
        template_alias=args.template,
        config_name=args.config,
        cpus=args.cpus,
        memory_mb=args.memory,
        start_ssh_port=args.ssh_port,
        start=args.start,
        gui=args.gui,
    )


def cmd_ssh(args: argparse.Namespace, vbox: VBoxClient) -> None:
    open_ssh(vbox, args.name, user=args.user, port=args.port)


def cmd_provision(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if not args.script:
        wizard_provision_vm(vbox, args.name)
        return
    script_path = Path(args.script)
    if not script_path.is_file():
        candidate = SCRIPTS_DIR / (args.script if args.script.endswith(".sh") else f"{args.script}.sh")
        script_path = candidate
    provision_vm(vbox, args.name, script_path, user=args.user, port=args.port)


def cmd_list(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if vbox.dry_run:
        target = "runningvms" if args.running else "vms"
        vbox.run(["list", target], capture=True)
        return
    print_vm_status_list(vbox, running_only=args.running)


def cmd_start(args: argparse.Namespace, vbox: VBoxClient) -> None:
    start_type = "gui" if args.gui else "headless"
    print_info(f"Iniciando {c_title(args.name)} em modo {start_type}...")
    vbox.run(["startvm", args.name, "--type", start_type])
    print_ok(f"'{args.name}' iniciada.")


def cmd_stop(args: argparse.Namespace, vbox: VBoxClient) -> None:
    action = "poweroff" if args.force else "acpipowerbutton"
    label = "forçado (poweroff)" if args.force else "gracioso (ACPI)"
    print_info(f"Solicitando desligamento {label} para {c_title(args.name)}...")
    vbox.run(["controlvm", args.name, action])
    print_ok(f"Comando enviado para '{args.name}'.")


def cmd_destroy(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if not args.yes and not vbox.dry_run:
        if not ask_yes_no(f"Remover permanentemente a VM '{args.name}' e seus discos?", default=False):
            print_info("Operação cancelada.")
            return

    if args.force:
        vbox.run(["controlvm", args.name, "poweroff"], capture=True, check=False)

    print_info(f"Removendo VM {c_title(args.name)}...")
    vbox.run(["unregistervm", args.name, "--delete"])
    print_ok(f"VM '{args.name}' removida.")


def cmd_info(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if vbox.dry_run:
        vbox.run(["showvminfo", args.name, "--machinereadable"], capture=True)
        return

    data = vbox.get_vm_info(args.name)
    state = data.get("VMState", "-")
    state_fmt = c_ok(state) if state == "running" else c_dim(state)
    ssh_port = vbox.get_vm_ssh_port(args.name)
    ssh_info = f"127.0.0.1:{ssh_port}" if ssh_port else "-"
    fields = [
        ("Nome", c_title(data.get("name", args.name))),
        ("Estado", state_fmt),
        ("UUID", c_dim(data.get("UUID", "-"))),
        ("Grupo", data.get("groups", "-")),
        ("Hardware", f"{data.get('cpus', '-')} vCPU · {data.get('memory', '-')} MB RAM · {data.get('vram', '-')} MB VRAM"),
        ("Rede", f"NIC1={data.get('nic1', '-')}  |  NIC2={data.get('nic2', '-')}"),
        ("SSH (NAT)", c_brand(ssh_info) if ssh_port else c_dim("-")),
    ]
    lines = [f"{pad_right(c_brand(k), 12)} {v}" for k, v in fields]
    print()
    print_panel(f"Detalhes — {args.name}", lines)


def cmd_snapshot(args: argparse.Namespace, vbox: VBoxClient) -> None:
    cmd = ["snapshot", args.vm_name, "take", args.snapshot_name]
    if args.description:
        cmd.extend(["--description", args.description])
    print_info(f"Criando snapshot '{args.snapshot_name}' na VM '{args.vm_name}'...")
    vbox.run(cmd)
    print_ok("Snapshot criado com sucesso.")


def cmd_restore(args: argparse.Namespace, vbox: VBoxClient) -> None:
    if args.force:
        vbox.run(["controlvm", args.vm_name, "poweroff"], capture=True, check=False)
    print_info(f"Restaurando VM '{args.vm_name}' para o snapshot '{args.snapshot_name}'...")
    vbox.run(["snapshot", args.vm_name, "restore", args.snapshot_name])
    print_ok(f"VM '{args.vm_name}' restaurada para '{args.snapshot_name}'!")


def cmd_add_template(_args: argparse.Namespace, vbox: VBoxClient) -> None:
    wizard_add_template(vbox)


# ---------------------------------------------------------------------------
# Parser CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Simula os comandos sem executá-los.",
    )
    common.add_argument(
        "--vboxmanage",
        default=argparse.SUPPRESS,
        help="Caminho explícito para o executável VBoxManage.",
    )

    parser = argparse.ArgumentParser(
        prog="lab.py",
        description="vbox-lab — Automação VirtualBox (ISOs, Unattended, Linked Clones, SSH e Snapshots).\n"
        "Execute sem argumentos para abrir o menu interativo.",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.set_defaults(dry_run=False, vboxmanage=None, func=None)

    subparsers = parser.add_subparsers(dest="command")

    # create-base
    p_base = subparsers.add_parser(
        "create-base",
        aliases=["base"],
        parents=[common],
        help="Cria VM base do zero (baixa ISO com SHA256 ou usa ISO local; suporta --unattended).",
    )
    p_base.add_argument("name", nargs="?", help="Nome da VM base (ex.: tpl-debian-jessie).")
    p_base.add_argument("-d", "--distro", help="Chave da distro em distros.json.")
    p_base.add_argument("--iso", help="Caminho para .iso local (dispensa download).")
    p_base.add_argument("--ostype", help="Tipo de SO no VirtualBox (ex.: Debian_64, OpenSUSE_64).")
    p_base.add_argument("--cpus", type=int, help="Quantidade de vCPUs.")
    p_base.add_argument("--memory", type=int, help="Memória RAM em MB.")
    p_base.add_argument("--disk", type=int, help="Tamanho do disco virtual em GB.")
    p_base.add_argument("--unattended", action="store_true", help="Usa VBoxManage unattended install.")
    p_base.add_argument("--user", default="lab", help="Usuário para modo --unattended (padrão: lab).")
    p_base.add_argument("--password", default="lab123", help="Senha para modo --unattended (padrão: lab123).")
    p_base.add_argument("--timezone", default="America/Sao_Paulo", help="Fuso horário (padrão: America/Sao_Paulo).")
    p_base.add_argument("--no-verify", action="store_true", help="Pula verificação SHA256 da ISO.")
    p_base.add_argument("--no-start", action="store_true", help="Não abre a VM após criar.")
    p_base.set_defaults(func=cmd_create_base)

    # distros
    p_distros = subparsers.add_parser("distros", parents=[common], help="Lista as distros de distros.json.")
    p_distros.set_defaults(func=cmd_distros)

    # isos
    p_isos = subparsers.add_parser("isos", parents=[common], help="Lista ou limpa o cache de ISOs em isos/.")
    p_isos.add_argument("--clean", action="store_true", help="Apaga todas as ISOs do cache local.")
    p_isos.set_defaults(func=cmd_isos)

    # create / new
    p_create = subparsers.add_parser(
        "create",
        aliases=["new"],
        parents=[common],
        help="Cria um Linked Clone a partir de um template (ou abre assistente).",
    )
    p_create.add_argument("name", nargs="?", help="Nome da nova VM.")
    p_create.add_argument("-t", "--template", help="Alias do template em templates.json.")
    p_create.add_argument("-c", "--config", default="dev", help="Perfil em configs/ (padrão: dev).")
    p_create.add_argument("--cpus", type=int, help="Sobrescreve vCPUs do perfil.")
    p_create.add_argument("--memory", type=int, help="Sobrescreve RAM (MB) do perfil.")
    p_create.add_argument("--ssh-port", type=int, help="Sobrescreve porta local SSH (NAT).")
    p_create.add_argument("--start", action="store_true", help="Inicia a VM após criar.")
    p_create.add_argument("--gui", action="store_true", help="Usa janela gráfica com --start.")
    p_create.set_defaults(func=cmd_create)

    # batch
    p_batch = subparsers.add_parser(
        "batch",
        parents=[common],
        help="Cria várias VMs Linked Clone em lote com portas SSH sequenciais.",
    )
    p_batch.add_argument("prefix", help="Prefixo dos nomes (ex.: node -> node-01, node-02...).")
    p_batch.add_argument("-n", "--count", type=int, required=True, help="Quantidade de VMs a criar.")
    p_batch.add_argument("-t", "--template", required=True, help="Alias do template em templates.json.")
    p_batch.add_argument("-c", "--config", default="dev", help="Perfil em configs/ (padrão: dev).")
    p_batch.add_argument("--cpus", type=int, help="Sobrescreve vCPUs do perfil.")
    p_batch.add_argument("--memory", type=int, help="Sobrescreve RAM (MB) do perfil.")
    p_batch.add_argument("--ssh-port", type=int, default=2222, help="Porta SSH inicial (padrão: 2222).")
    p_batch.add_argument("--start", action="store_true", help="Inicia todas as VMs após criar.")
    p_batch.add_argument("--gui", action="store_true", help="Usa janela gráfica com --start.")
    p_batch.set_defaults(func=cmd_batch)

    # ssh
    p_ssh = subparsers.add_parser("ssh", parents=[common], help="Abre sessão SSH na VM detectando a porta NAT.")
    p_ssh.add_argument("name", help="Nome da VM.")
    p_ssh.add_argument("-u", "--user", default="lab", help="Usuário SSH (padrão: lab).")
    p_ssh.add_argument("-p", "--port", type=int, help="Porta SSH local (se omitido, detecta automaticamente).")
    p_ssh.set_defaults(func=cmd_ssh)

    # provision
    p_prov = subparsers.add_parser(
        "provision",
        parents=[common],
        help="Envia e executa um script de scripts/post_install/ na VM via SSH.",
    )
    p_prov.add_argument("name", help="Nome da VM.")
    p_prov.add_argument("script", nargs="?", help="Nome ou caminho do script (ex.: debian-jessie, opensuse).")
    p_prov.add_argument("-u", "--user", default="lab", help="Usuário SSH (padrão: lab).")
    p_prov.add_argument("-p", "--port", type=int, help="Porta SSH local (auto-detectada se omitida).")
    p_prov.set_defaults(func=cmd_provision)

    # list / ls
    p_list = subparsers.add_parser("list", aliases=["ls"], parents=[common], help="Lista VMs e seus estados.")
    p_list.add_argument("--running", action="store_true", help="Mostra apenas VMs ligadas.")
    p_list.set_defaults(func=cmd_list)

    # start
    p_start = subparsers.add_parser("start", parents=[common], help="Liga uma VM.")
    p_start.add_argument("name", help="Nome da VM.")
    p_start.add_argument("--gui", action="store_true", help="Abre com janela gráfica (padrão: headless).")
    p_start.set_defaults(func=cmd_start)

    # stop
    p_stop = subparsers.add_parser("stop", parents=[common], help="Desliga uma VM.")
    p_stop.add_argument("name", help="Nome da VM.")
    p_stop.add_argument("-f", "--force", action="store_true", help="Força desligamento imediato (poweroff).")
    p_stop.set_defaults(func=cmd_stop)

    # destroy / rm
    p_destroy = subparsers.add_parser("destroy", aliases=["rm"], parents=[common], help="Remove uma VM e seus discos.")
    p_destroy.add_argument("name", help="Nome da VM.")
    p_destroy.add_argument("-f", "--force", action="store_true", help="Força poweroff antes de remover.")
    p_destroy.add_argument("-y", "--yes", action="store_true", help="Não pede confirmação.")
    p_destroy.set_defaults(func=cmd_destroy)

    # info
    p_info = subparsers.add_parser("info", parents=[common], help="Mostra resumo de hardware, rede e porta SSH.")
    p_info.add_argument("name", help="Nome da VM.")
    p_info.set_defaults(func=cmd_info)

    # templates
    p_tpl = subparsers.add_parser("templates", parents=[common], help="Lista templates cadastrados.")
    p_tpl.set_defaults(func=cmd_templates)

    # add-template
    p_add_tpl = subparsers.add_parser(
        "add-template",
        parents=[common],
        help="Assistente para finalizar/cadastrar uma VM base como template.",
    )
    p_add_tpl.set_defaults(func=cmd_add_template)

    # configs
    p_cfg = subparsers.add_parser("configs", parents=[common], help="Lista perfis de hardware/rede em configs/.")
    p_cfg.set_defaults(func=cmd_configs)

    # snapshot
    p_snap = subparsers.add_parser("snapshot", parents=[common], help="Cria um checkpoint/snapshot em uma VM.")
    p_snap.add_argument("vm_name", help="Nome da VM no VirtualBox.")
    p_snap.add_argument("snapshot_name", help="Nome do snapshot.")
    p_snap.add_argument("-d", "--description", help="Descrição opcional.")
    p_snap.set_defaults(func=cmd_snapshot)

    # restore
    p_restore = subparsers.add_parser("restore", parents=[common], help="Restaura uma VM para um snapshot anterior.")
    p_restore.add_argument("vm_name", help="Nome da VM no VirtualBox.")
    p_restore.add_argument("snapshot_name", help="Nome do snapshot.")
    p_restore.add_argument("-f", "--force", action="store_true", help="Força poweroff antes de restaurar.")
    p_restore.set_defaults(func=cmd_restore)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    vbox = VBoxClient(vboxmanage_path=args.vboxmanage, dry_run=args.dry_run)

    try:
        if args.func is None:
            run_interactive_menu(vbox)
        else:
            args.func(args, vbox)
        return 0
    except LabError as exc:
        print_err(str(exc))
        return 1
    except KeyboardInterrupt:
        print(f"\n  {c_warn('Operação interrompida.')}", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
