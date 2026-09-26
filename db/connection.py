import pymysql
from .config import DB_CONFIG, TANK_DB_CONFIG


def get_db_connection():
    return pymysql.connect(**DB_CONFIG)


def get_tank_db_connection():
    return pymysql.connect(**TANK_DB_CONFIG)