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
