from __future__ import annotations

import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))



# Config reads the environment once, at the first import of app.config, so in
# a full run whichever test file imported it first decided the settings for
# all the others. Give every run the values the test files set for themselves.
os.environ.update({
    "FLASK_ENV": "development",
    "AUTH_DISABLED": "true",
    "JWT_SECRET_KEY": "test",
    "DATABASE_URL": "sqlite+pysqlite:///:memory:",
    "BOOTSTRAP_ADMIN_USERNAME": "admin",
    "BOOTSTRAP_ADMIN_PASSWORD": "password",
    "INTERNAL_SERVICE_KEY": "test-service-key-12345",
    "EPS_BASE_URL": "http://ips.test",
    "EPS_API_KEY": "test-ips-key",
})
