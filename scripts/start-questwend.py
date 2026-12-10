"""Entry point for start-model.ps1's QuestWend profile adapter."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.questwend_profile import launch

if __name__ == "__main__":
    launch(ROOT, sys.argv[1], sys.argv[2])
