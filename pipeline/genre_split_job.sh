#!/bin/sh
# What the "Genre split lookups" workflow runs (tools/genre-split branch)
set -e
python pipeline/genre_split.py places reports/genre_split_places.json \
  "Jamaica" "Trinidad and Tobago" "Guadeloupe" "Martinique" "Haiti" "Cuba" "Cocula, Jalisco" "Jalisco" "Northeastern Mexico" \
  "Texas" "Sertão" "Recife" "Northeast Region, Brazil" "Republic of the Congo" "Democratic Republic of the Congo" "Cameroon" \
  "Ivory Coast" "Zimbabwe" "Sahara" "Addis Ababa" "Egypt" "Turkey" "Greece" "Socialist Federal Republic of Yugoslavia" \
  "France" "Shanghai" "Hong Kong" "Indonesia" "Java" "United States" "United Kingdom" "Louisiana" "Japan" "Bengal" \
  "Kinshasa" "Brazzaville" "Angola" "Douala" "Tuareg people" "Republic of China (1912–1949)"
