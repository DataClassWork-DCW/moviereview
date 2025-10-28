# imdb_import.py
import pandas as pd
import argparse
from hbase_client import HBaseClient
import sys

def import_movies(file_path, sep='\t', chunk_size=5000):
    hb = HBaseClient()
    df_iter = pd.read_csv(file_path, sep=sep, dtype=str, chunksize=chunk_size, low_memory=False)
    total = 0
    for chunk in df_iter:
        for _, row in chunk.iterrows():
            tconst = row.get('tconst') or row.get('movie_id') or None
            if not tconst:
                continue
            rk = f"movie:{tconst}"
            title = row.get('primaryTitle') or row.get('title') or ''
            year = row.get('startYear') or ''
            genres = row.get('genres') or ''
            synopsis = row.get('description') or row.get('synopsis') or ''
            avg = row.get('averageRating') or row.get('average_rating') or '0'
            votes = row.get('numVotes') or row.get('num_votes') or '0'
            hb.put('movies', rk, {
                'info:title': title,
                'info:year': str(year),
                'info:genres': genres.replace('|', ','),
                'info:synopsis': synopsis,
                'stats:average_rating': str(avg),
                'stats:num_votes': str(votes)
            })
            total += 1
        print(f"Imported {total} rows so far.")
    print(f"Done. Total imported: {total}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--file', '-f', required=True, help='Path to imdb tsv/csv file')
    parser.add_argument('--sep', default='\t', help='separator, default tab')
    args = parser.parse_args()
    import_movies(args.file, sep=args.sep)
