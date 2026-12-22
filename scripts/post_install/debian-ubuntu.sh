#!/usr/bin/env bash
# Provisionamento padrão para Debian 12+ e Ubuntu Server LTS.

set -euo pipefail

echo "[vbox-lab] Atualizando índices de pacotes..."
sudo apt-get update -y

echo "[vbox-lab] Instalando utilitários básicos..."
sudo apt-get install -y curl git htop vim net-tools ca-certificates

echo "[vbox-lab] Provisionamento Debian/Ubuntu concluído!"
