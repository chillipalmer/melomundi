# Music atlas pilot audit

Upload the contents (including hidden `.github` directory) to a GitHub repository. Open Actions → Music atlas pilot audit → Run workflow. Download audit-results from the completed run. Alternatively run `python audit.py` with Python 3.10+ and internet access. No dependencies. Set AUDIT_PAGES to change the page limit.

This pilot samples up to 5,000 artist/place relationships, not necessarily unique artists, using selected exact Wikidata occupations and musical groups. It excludes artists without known birth/formation places, so cannot measure global location completeness. It does not classify geographical precision, query MusicBrainz directly, or establish image reuse rights. Country and place counts may overlap. The public SPARQL service may time out; partial outputs are saved on failure. The next stage should use bulk dumps, broader occupation taxonomy and place-type classification.
