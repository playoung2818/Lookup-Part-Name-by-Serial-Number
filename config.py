import logging

class Config:
    SQLALCHEMY_DATABASE_URI = (
        "postgresql://postgres.avcznjglmqhmzqtsrlfg:"
        "***REMOVED***@aws-0-us-east-2.pooler.supabase.com:6543/postgres"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    LOG_LEVEL = logging.INFO

