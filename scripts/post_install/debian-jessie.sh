#!/usr/bin/env bash
# Provisionamento para Debian 8 (Jessie — arquivado/EOL).
# Corrige os repositórios para archive.debian.org e instala utilitários essenciais.

set -euo pipefail

echo "[vbox-lab] Configurando repositórios archive.debian.org para Debian Jessie..."
sudo tee /etc/apt/sources.list >/dev/null <<'EOF'
deb http://archive.debian.org/debian jessie main contrib non-free
deb http://archive.debian.org/debian-security jessie/updates main contrib non-free
EOF

echo 'Acquire::Check-Valid-Until "false";' | sudo tee /etc/apt/apt.conf.d/99no-check-valid-until >/dev/null

echo "[vbox-lab] Atualizando índices de pacotes..."
sudo apt-get update -o Acquire::Check-Valid-Until=false

echo "[vbox-lab] Instalando utilitários básicos..."
sudo apt-get install -y --force-yes curl git htop vim net-tools ca-certificates

echo "[vbox-lab] Provisionamento Debian Jessie concluído!"
