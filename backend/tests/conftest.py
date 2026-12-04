import os
import sys

# Ensure tests use in-memory SQLite instead of requiring PostgreSQL driver
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
