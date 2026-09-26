import pymysql

DB_CONFIG = {
    'host': '127.0.0.1',
    'user': 'root',
    'password': '',
    'database': 'alltankdata',
    'charset': 'utf8mb4',
    'cursorclass': pymysql.cursors.DictCursor
}

TANK_DB_CONFIG = {
    'host': '127.0.0.1',
    'user': 'root',
    'password': '',
    'database': 'alltankdata',
    'charset': 'utf8mb4',
    'cursorclass': pymysql.cursors.DictCursor
}

VALID_TANKS = {1: 'tank1', 2: 'tank2', 3: 'tank3'}