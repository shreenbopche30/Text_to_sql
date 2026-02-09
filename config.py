#config.py
import os
from dotenv import load_dotenv

load_dotenv()

# OpenAI
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')

# Database configs
DB_CONFIGS = {
    'mysql': {
        'host': os.getenv('MYSQL_HOST', 'localhost'),
        'user': os.getenv('MYSQL_USER'),
        'password': os.getenv('MYSQL_PASSWORD'),
        'port': int(os.getenv('MYSQL_PORT', 3306))
    },
    'postgresql': {
        'host': os.getenv('PG_HOST', 'localhost'),
        'user': os.getenv('PG_USER'),
        'password': os.getenv('PG_PASSWORD'),
        'port': int(os.getenv('PG_PORT', 5432))
    }
}

# Cache settings
CACHE_TTL = 300  # 5 minutes