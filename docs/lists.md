# List-only mode

`sellbird lists` builds a call-and-visit list and does nothing else. It reads
OpenStreetMap for the kinds of business you name, in the areas you name, and
writes one CSV.

It is for an operator who wants to phone or visit, or who may not send cold
email at all where they work. Nothing is saved to the database: no company, no
person, no draft. A running Sellbird has nothing from this list to write to.

## Set it up

In the config file Sellbird reads (`sellbird.local.yaml` if it exists, else
`sellbird.yaml`):

```yaml
lists:
  areas:                  # your name for the place: its ISO 3166-2 code
    Alicante: "ES-A"
    Colorado: "US-CO"
  segments:               # your name for the segment: the OpenStreetMap tags
    glazier: ["craft=glaziery", "shop=glaziery", "craft=window_construction"]
    builder: ["craft=builder", "office=construction_company"]
```

An area is any region OpenStreetMap carries an `ISO3166-2` tag for: a
province, a state, a county. Tags are written `key=value`, as on
[the OpenStreetMap wiki](https://wiki.openstreetmap.org/wiki/Map_features). A
business that fits two segments is listed under the first.

## Run it

```bash
sellbird lists                              # every segment, every area
sellbird lists --segment glazier --area Alicante
sellbird lists --out visits.csv
```

The file is `data/exports/lists.csv` unless you say otherwise. With
`language: "es"` the headers and statuses are in Spanish.

| Column | What it holds |
|---|---|
| `segment`, `area` | Your own names, from the config |
| `name`, `address`, `town` | As mapped |
| `phone` | Every number the business publishes, ` / ` between them |
| `public_email` | The address the business itself put on the map, if any |
| `website` | As mapped |
| `contact_status` | `Not contacted`, `Do not contact`, or whatever you typed |
| `notes` | Yours |
| `source` | The OpenStreetMap page the row came from |

## The contact status is yours

Open the CSV, type what happened (`Called`, `Visited, call back in March`) in
`contact_status` and `notes`, and save it. Run `sellbird lists` again on the
same file and:

- what you typed is kept;
- new businesses are added as `Not contacted`;
- a business you worked on stays in the list even if it has left the map;
- anything on `compliance.do_not_contact` (by website or by address) is marked
  `Do not contact`, whatever was typed before.

## What to expect from the data

OpenStreetMap has what volunteers mapped, which for trades is a fraction of
the market: a few dozen businesses for a province is normal. Treat the list as
a start. Many rows are a name and a place on the map and nothing else: fewer
than a third carried a phone number in the run this was written from, and few
have an email.

The summary prints the date of the map copy the list was read from. A public
Overpass server can lag months behind OpenStreetMap.

A public email address on a map is not permission to send marketing to it.
Whether you may email a business you have no relationship with depends on
where you and they are; in several European countries the answer is no without
consent, for companies too. The list is for calls and visits first.

## The Overpass servers

One request per area, one area at a time, to the public Overpass servers
Sellbird's OpenStreetMap source uses. They are volunteer infrastructure:

- a server that throttles or is down is skipped and the next one is asked, up
  to three rounds for each area;
- a failure is never read as "no businesses here". An area no server answered
  for is named at the end as not searched, the rows the file already had for
  it are kept, and the command exits with an error so you run it again
  (`--area` searches just that one);
- a server that says you are blocked is not asked again in that run. Take it
  out of the list rather than keep asking it;
- to use your own instance, or other servers, set them in order:

```yaml
lists:
  overpass_endpoints:
    - "https://overpass.example/api/interpreter"
```

## The paid source: DataForSEO

OpenStreetMap is free and thin: most of its rows carry a name and a point on
the map, and no phone number. DataForSEO sells Google Business data as a
database, with the phone number on nearly every row, for about $0.37 per
thousand businesses. `--source dataforseo` writes the same file from it.

Set it up under `lists.dataforseo`. It searches a circle, not a boundary, so
each area is a circle that covers it and the postcode prefixes that belong to
it; a business in the circle whose postcode starts with none of them is left
out. Segments are Google Business category names, ten at most each:

```yaml
lists:
  dataforseo:
    max_per_search: 300        # the most businesses one search may return
    areas:
      Northshire:
        circle: "10.5,20.5,40"   # latitude,longitude,radius in km
        postcodes: ["10"]
    segments:
      glaziers: ["glass_shop", "glazier"]
```

Create the account yourself and type its two keys into `.env` yourself, never
into a chat: `DATAFORSEO_LOGIN` is the account's email and
`DATAFORSEO_PASSWORD` is the API password its dashboard shows under API
Access, not the password you sign in with.

```
sellbird lists --categories glass                    # the category names it has (free)
sellbird lists --source dataforseo --estimate        # the most a run can cost; calls nothing
sellbird lists --source dataforseo --max-spend 0.60  # run it, and stop at 60 cents
```

What keeps the bill small and known:

- `--estimate` needs no keys and calls nothing. It prints the worst case:
  every search full. You pay for the businesses that exist.
- Before any paid search, the category names are checked against DataForSEO's
  own list, which is free. A name it doesn't have stops the run with the
  nearest ones it does have, and nothing is charged.
- Each search is sized to what is left under `--max-spend` (one dollar unless
  you set it), and the bill is read back from every answer. At the cap the run
  stops, writes what it has, and names the searches it did not make. The rows
  the file already had for those are kept.
- With `DATAFORSEO_SANDBOX` set, the answers are invented sample businesses,
  free of charge. They go to `lists.sandbox.csv`, never into your real list.

Both sources can share one file. Each retires only its own rows, so a paid run
leaves the OpenStreetMap rows where they are. A business the file already has
from the other source is not listed twice: the row you already have keeps its
place, status and notes, and takes what it lacked, usually the phone number.
Two rows count as one business when they share a phone number, or a website in
the same area, or the same name in the same town. A name alone is not enough,
so a business that is written differently in each source can still appear
twice.

It is Google Business data as DataForSEO last read it, not a live check: a
number can be out of date, and a business that has closed for good is left
out only once Google says so.
