from .db import Database


def create_database(location):
    if location.startswith(('postgresql://', 'postgres://')):
        from .postgres import PostgresDatabase
        return PostgresDatabase(location)
    if '://' in location:
        raise ValueError('Unsupported database scheme')
    return Database(location)
