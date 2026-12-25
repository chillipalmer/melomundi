#!/bin/sh
# What the "Genre split lookups" workflow runs (tools/genre-split branch)
set -e
python pipeline/genre_split.py places reports/genre_split_places2.json \
  "Peru" "Uruguay" "Mexico" "Southwestern United States" "Pernambuco" "Iran" "India" "Tuva" "Mongolia" "Ethiopia" \
  "Sudan" "Mali" "Sri Lanka" "Bali" "Bulgaria" "North Macedonia" "Romania" "Moldova" "Galicia (Spain)" "Asturias" \
  "Kazakhstan" "Kyrgyzstan" "Malaysia" "Singapore" "Greece" "Cuba" "Ivory Coast" "Egypt" "Turkey" "Angola" "Zimbabwe"
