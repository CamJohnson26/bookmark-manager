def get_all_urls_for_embedding_query(connection_pool):
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute("SELECT id, url, title, summary FROM url ORDER BY id")
        records = cursor.fetchall()
        cursor.close()
        return [
            {
                "id": record[0],
                "url": record[1],
                "title": record[2],
                "summary": record[3],
            }
            for record in records
        ]
    finally:
        if conn:
            connection_pool.putconn(conn)
