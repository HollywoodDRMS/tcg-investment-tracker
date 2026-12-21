# Hold Watch (TCG investment tracker)

Ranks Pokémon and One Piece cards and sealed product by how steadily their TCGplayer price has climbed.

- `scripts/build.py`: the price robot. Downloads prices from tcgcsv.com, keeps history, scores items, writes `rankings.json`.
- `.github/workflows/daily.yml`: runs the robot every night and saves the results to the `data` branch.
- `site/index.html`: the web page. It gets copied to the `data` branch, which GitHub Pages serves.

Shows past price trends only. Not financial advice.
