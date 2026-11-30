import os

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev",
)
HOLD_MINUTES = int(os.getenv("HOLD_MINUTES", "5"))
