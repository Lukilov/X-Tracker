# X Profile Export (JSON)

Skripta izvozi javne objave iz enega X profila v JSON (za raziskovalno analizo).

## 1) Priprava

1. Ustvari X developer aplikacijo in pridobi **Bearer Token**.
2. Kopiraj `.env.example` v `.env` in vpiši token:

```bash
cp .env.example .env
# nato uredi .env
```

## 2) Namestitev

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 3) Zagon

```bash
python scripts/x_profile_export.py --username nasa --output data/nasa_posts.json
```

Opcije:

- `--include-replies` vključi odgovore.
- `--include-retweets` vključi reposte/retweete.
- `--page-size 100` določa velikost strani (5-100).
- `--include-comments` pobere komentarje (odgovore) pod vsako objavo.
- `--max-comments-per-post 500` omeji komentarje na objavo.
- `--comments-page-size 100` določa velikost strani za komentarje (10-100).

Primer z komentarji:

```bash
python scripts/x_profile_export.py \
  --username nasa \
  --include-comments \
  --max-comments-per-post 300 \
  --output data/nasa_posts_with_comments.json
```

## Izhodna JSON struktura

- `username`: uporabniško ime profila
- `exported_at_utc`: čas izvoza
- `total_posts`: število izvoženih objav
- `statements`: seznam vseh besedil objav
- `total_comments`: število izvoženih komentarjev
- `comment_statements`: seznam vseh besedil komentarjev
- `comments_by_post_id`: komentarji grupirani po ID objave
- `posts`: surovi zapisi objav (id, text, created_at, metrics ...)

## Opombe

- Število dostopnih objav je odvisno od tvojega X API paketa in omejitev.
- Komentarji se berejo prek `search/recent`; pri nekaterih API paketih to pomeni predvsem novejše komentarje (ne nujno celotna zgodovina).
- Uporabljaj samo za zakonite in etične raziskovalne namene ter skladno s pogoji platforme.

## Free scraping (best-effort, brez API)

Ce hoces brezplacno varianto, uporabi Playwright scraper (ni garantirano, da dobis cisto vse objave).

### Zagon

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium

python scripts/x_scrape_profile.py \
  --profile-url https://x.com/nasa \
  --output data/nasa_scraped.json \
  --db data/nasa_scraped.db
```

Koristne opcije:

- Privzeto odpre browser okno (headed); za neviden zagon uporabi `--headless`.
- `--user-data-dir .pw-user` shrani session/cookies med zagoni.
- `--max-scrolls 500` vec poskusov za daljse profile.
- `--stop-after-no-new 10` ustavi, ko ni novih objav.

Primer z vizualnim browserjem:

```bash
python scripts/x_scrape_profile.py \
  --profile-url https://x.com/nasa \
  --user-data-dir .pw-user \
  --output data/nasa_scraped.json
```

### Kaj dobis

- JSON datoteko z vsemi najdenimi objavami (`posts`)
- opcijsko SQLite bazo (`posts` tabela, deduplikacija po `status_id`)

### Omejitve

- To je best-effort scraping: popolna zgodovina ni zagotovljena.
- X lahko spremeni UI/omejevanje in skripta potem potrebuje popravke.
- Uporabljaj skladno s pogoji platforme in zakonodajo.

### Ce se ustavi pri ~100 objavah

To je pogosto X timeline/login omejitev. Poskusi:

1. z `--user-data-dir .pw-user` (headed je zdaj privzeto)
2. v odprtem browserju se dejansko prijavi v X
3. pusti skripto teci naprej po prijavi

Skripta zdaj tudi zazna login/signup zid in izpise razlog za ustavitev.

### Manual login wait

Nova opcija `--login-wait-timeout-sec` (default `180`) v headed nacinu:

- ce skripta zazna login/signup zid, pocaka da se prijavis v odprtem oknu,
- po uspešni prijavi nadaljuje samodejno.

Primer:

```bash
python scripts/x_scrape_profile.py \
  --profile-url https://x.com/lukamesec \
  --user-data-dir .pw-user \
  --login-wait-timeout-sec 600 \
  --max-scrolls 2000 \
  --stop-after-no-new 30 \
  --scroll-wait-ms 2500 \
  --output data/luka_mesec_posts.json \
  --db data/luka_mesec_posts.db
```

### Vec zaporednih prehodov (multi-pass)

Ce se zgodovina nalaga nestabilno, lahko zazenes vec zaporednih prehodov. Skripta vsak prehod deduplicira v isti SQLite (`status_id`), nato izvozi enoten JSON:

```bash
python scripts/x_scrape_batch.py \
  --profile-url https://x.com/lukamesec \
  --user-data-dir .pw-user \
  --passes 8 \
  --stop-after-stale-passes 2 \
  --max-scrolls 2000 \
  --stop-after-no-new 30 \
  --scroll-wait-ms 2500 \
  --output data/luka_mesec_posts.json \
  --db data/luka_mesec_posts.db
```

Opomba: ce X prikaze hard login/timeline zid, veckratni prehodi lahko vseeno ostanejo na istem maksimumu.
