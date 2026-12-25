#!/bin/sh
# What the "Genre split lookups" workflow runs (tools/genre-split branch)
set -e
python pipeline/genre_split.py check reports/genre_split_check.json \
  "Turkish pop" "Galician traditional music" "Asturian music" "Galician folk music" "Mongolian throat singing" \
  "khöömii" "Tuvan throat singing" "canto popular uruguayo" "Nubian music" "Sinhala music" "Sinhala pop" \
  "Balinese gamelan" "gamelan Bali" "Javanese gamelan" "French pop" "Indonesian pop" "Persian pop" \
  "Macedonian folk music" "Moldovan folk music" "Romanian folk music" "Bulgarian folk music" "Sudanese music" \
  "Mande music" "griot" "Ethiopian music" "Kazakh music" "Kyrgyz music" "Malaysian music" "Singaporean music" \
  "Persian traditional music" "Egyptian shaabi" "Cuban rumba" "baila" "Sinhala song"
