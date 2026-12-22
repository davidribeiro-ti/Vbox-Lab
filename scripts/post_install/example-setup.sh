#!/usr/bin/env bash
# Script de exemplo para provisionamento pós-instalação (post_install).
# Copie e adapte conforme a necessidade do seu laboratório.

set -euo pipefail

echo "[vbox-lab] Atualizando índices de pacotes..."
sudo apt-get update -y

echo "[vbox-lab] Instalando utilitários básicos..."
sudo apt-get install -y curl git htop vim

echo "[vbox-lab] Provisionamento concluído."
