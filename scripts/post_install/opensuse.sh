#!/usr/bin/env bash
# Provisionamento para openSUSE (Leap / Tumbleweed) usando zypper.

set -euo pipefail

echo "[vbox-lab] Atualizando repositórios zypper..."
sudo zypper --non-interactive refresh

echo "[vbox-lab] Instalando utilitários básicos..."
sudo zypper --non-interactive install -y curl git htop vim net-tools

echo "[vbox-lab] Provisionamento openSUSE concluído!"
