#!/usr/bin/env bash
# Lance Tri Photos (crée l'environnement Python au premier lancement).
cd "$(dirname "$0")" || exit 1

# Environnement incomplet (création ratée lors d'un lancement précédent) : on repart de zéro.
if [ -d .venv ] && [ ! -f .venv/bin/activate ]; then
  rm -rf .venv
fi

if [ ! -d .venv ]; then
  echo "Première utilisation : installation (quelques minutes)…"
  if ! python3 -m venv .venv; then
    rm -rf .venv
    PYV=$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null)
    echo
    echo "Il manque le module « venv » de Python. Installe-le avec :"
    echo "    sudo apt install python3-venv python${PYV}-venv"
    echo "puis relance : ./lancer-linux.sh"
    exit 1
  fi
fi

. .venv/bin/activate || exit 1
python -m pip install -q --disable-pip-version-check -r requirements.txt || {
  echo "L'installation des modules a échoué (voir le message ci-dessus)."
  exit 1
}
python tri_photos.py "$@"
