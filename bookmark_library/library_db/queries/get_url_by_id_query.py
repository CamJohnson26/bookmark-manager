def get_url_by_id_query(url_id, connection_pool):
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, created_at, url, title, summary FROM url WHERE id = %s",
            [int(url_id)],
        )
        record = cursor.fetchone()
        cursor.close()
        if record is None:
            return None
        return {
            "id": record[0],
            "created_at": record[1],
            "url": record[2],
            "title": record[3],
            "summary": record[4],
            "dirty": False,
        }
    finally:
        if conn:
            connection_pool.putconn(conn)
