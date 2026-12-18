#!/bin/bash
# Runs the code that was baked into the image (no git clone of upstream).
gunicorn app:app --bind 0.0.0.0:${PORT:-10000} &
exec python3 main.py
