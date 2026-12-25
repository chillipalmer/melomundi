#!/bin/sh
# What the "Genre split lookups" workflow runs (tools/genre-split branch)
set -e
python pipeline/genre_split.py texts reports/genre_split_unplaced.json reports/genre_split_texts.json
