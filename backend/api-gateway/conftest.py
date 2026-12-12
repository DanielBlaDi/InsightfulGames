"""Pone en sys.path el paquete compartido `orchestration` (backend/gateway-shared), como en la imagen Docker."""

import sys
from pathlib import Path

<<<<<<< HEAD:Backend/api-gateway/conftest.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway-shared"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Rate_limiting" / "escenario"))
=======
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway-shared"))
>>>>>>> origin/main:backend/api-gateway/conftest.py
