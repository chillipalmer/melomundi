#!/bin/sh
# What the "Genre split lookups" workflow runs (tools/genre-split branch)
set -e
python pipeline/genre_split.py check reports/genre_split_check.json \
  "novokomponovana" "newly composed folk music" "sungura" "Sinhala light music" "sarala gee" "Sri Lankan music" \
  "Indonesian rock" "Kazakh music" "Sinhala" "Romani music"
python pipeline/genre_split.py fetch reports/genre_split_lookups.json
