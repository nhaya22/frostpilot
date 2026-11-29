# Road network validation

Generated 2026-11-28T20:50:24+00:00 by `scripts/validate_network.py`.

* Network: `data/networks/edmonton_river_valley.geojson` — 573 segments, 68.0 km, OSM base 2026-06-01T08:52:28Z.
* Reference: City of Edmonton Road Network (9j8t-zm52), 963 road centreline parts in the padded bbox, fetched 2026-11-28T09:36:10+00:00.

## Topology (from OSM node ids, no coordinate snapping)
* Directed graph strongly connected (one-way rules respected): **True**
* Intersections: 376 nodes; undirected degree histogram {1: 40, 2: 43, 3: 158, 4: 133, 5: 2}
* One-way segments: 271; bridge segments: 5

## Geometry agreement with City centrelines
* Sample points: 7099 (every ~10 m along every segment)
* Median offset: **0.8 m**; 95th percentile: 2.7 m
* Within 5 m: 99% · within 10 m: 100% · within 15 m: 100%
* Street name consistent with City data: 554/573 segments ({'exact': 490, 'junction piece (cross street nearest)': 8, 'MISMATCH': 19, 'bridge deck named separately by City': 3, 'unnamed ramp/link': 53})

Offsets of a few metres are expected because OSM draws divided roads as two one-way carriageways
while the City dataset uses one centreline per road.

### Largest median offsets
| Segment | OSM name | Bridge | One-way | Median m | Max m | Nearest City street |
|---|---|---|---|---|---|---|
| SEG-0404 | 98 Avenue NW |  |  | 11.7 | 16.5 | GOVERNMENT CENTRE TRANSIT CENTRE NW |
| SEG-0567 | unnamed unclassified |  | yes | 10.2 | 12.2 | 87 AVENUE NW |
| SEG-0573 | unnamed service |  |  | 9.0 | 16.9 | 76 AVENUE NW |
| SEG-0572 | unnamed service |  |  | 7.3 | 13.8 | 76 AVENUE NW |
| SEG-0505 | Whyte Avenue NW |  |  | 5.7 | 5.9 | 82 AVENUE EASTBOUND NW |
| SEG-0142 | 109 Street NW |  | yes | 5.7 | 6.5 | 109 STREET SOUTHBOUND NW |
| SEG-0497 | Whyte Avenue NW |  | yes | 5.6 | 6.5 | 82 AVENUE NW |
| SEG-0155 | 109 Street NW |  | yes | 5.5 | 5.9 | 109 STREET NW |
| SEG-0513 | Whyte Avenue NW |  | yes | 5.0 | 5.0 | 82 AVENUE NW |
| SEG-0458 | Saskatchewan Drive NW |  | yes | 4.1 | 4.4 | SASKATCHEWAN DRIVE NW |
| SEG-0039 | 101 Street NW |  |  | 3.9 | 4.6 | 101 STREET NW |
| SEG-0158 | 109 Street NW |  | yes | 3.9 | 4.1 | 109 STREET NW |

### Name mismatches (manually reviewed)
Reviewed by hand. Geometry of each matches a City centreline within a few metres (see offsets), so these are naming differences, not wrong roads: (a) short pieces (mostly < 60 m) inside or next to junctions where the cross street's centreline is nearest; (b) naming conventions: the City calls Rossdale Road '104 Street' and Fort Hill Road 'Fort Hill'; (c) the 98 Avenue piece beside the Government Centre transit loop, where the City's nearest line is the transit-centre road (offset ~12 m).
* SEG-0043 OSM '102 Street NW' vs City '97 AVENUE WESTBOUND NW' — median offset 1.9 m, length 19 m
* SEG-0084 OSM '105 Street NW' vs City 'RIVER VALLEY ROAD EASTBOUND NW' — median offset 0.9 m, length 16 m
* SEG-0173 OSM '109 Street NW' vs City 'UNIVERSITY AVENUE NW' — median offset 0.8 m, length 19 m
* SEG-0198 OSM '111 Street NW' vs City '82 AVENUE EASTBOUND NW' — median offset 1.1 m, length 12 m
* SEG-0247 OSM '78 Avenue NW' vs City 'UNIVERSITY AVENUE NW' — median offset 0.7 m, length 49 m
* SEG-0251 OSM '79 Avenue NW' vs City '110 STREET NW' — median offset 2.2 m, length 4 m
* SEG-0323 OSM '85 Avenue NW' vs City '104 STREET SOUTHBOUND NW' — median offset 0.7 m, length 11 m
* SEG-0327 OSM '85 Avenue NW' vs City '104 STREET SOUTHBOUND NW' — median offset 0.6 m, length 12 m
* SEG-0337 OSM '86 Avenue NW' vs City '104 STREET SOUTHBOUND NW' — median offset 1.0 m, length 11 m
* SEG-0340 OSM '86 Avenue NW' vs City 'TOMMY BANKS WAY NW' — median offset 0.4 m, length 55 m
* SEG-0362 OSM '9160 Walterdale Hill NW' vs City 'QUEEN ELIZABETH PARKWAY NW' — median offset 0.3 m, length 391 m
* SEG-0404 OSM '98 Avenue NW' vs City 'GOVERNMENT CENTRE TRANSIT CENTRE NW' — median offset 11.7 m, length 48 m
* SEG-0406 OSM '98 Avenue NW' vs City '102 STREET NW' — median offset 0.6 m, length 12 m
* SEG-0415 OSM 'Bellamy Hill NW' vs City '103 STREET NW' — median offset 1.5 m, length 9 m
* SEG-0416 OSM 'Bellamy Hill NW' vs City '97 AVENUE WESTBOUND NW' — median offset 1.3 m, length 22 m
* SEG-0417 OSM 'Fort Hill Road NW' vs City 'FORT HILL NW' — median offset 1.3 m, length 94 m
* SEG-0418 OSM 'Fort Hill Road NW' vs City 'FORT HILL NW' — median offset 1.6 m, length 161 m
* SEG-0450 OSM 'Rossdale Road NW' vs City '104 STREET NW' — median offset 0.5 m, length 124 m
* SEG-0453 OSM 'Rossdale Road NW' vs City '104 STREET NW' — median offset 0.3 m, length 71 m

## Coverage of the City's public road network (reverse check)
* City public road centrelines (City/Province owned, no alleys) inside the box: 74.4 km; **92.2%** of that length lies within 15 m of a FrostPilot segment.
* By City road type: Roadway (Standard) 64.1 km (94%); Park Road 5.5 km (72%); Structure - Bridge 1.4 km (74%); Restricted Use 0.8 km (92%); Cul-de-sac:Primary 0.6 km (84%); Structure - Underpass 0.5 km (100%)
* Largest uncovered City roads: Saskatchewan Drive Nw (819 m), Victoria Parkway Nw (657 m), Queen Elizabeth Parkway Nw (638 m), 82 Avenue Westbound Nw (378 m), James Macdonald Bridge Nw (353 m), 110 Street Nw (318 m), 82 Avenue Eastbound Nw (285 m), 80 Avenue Nw (203 m)

Why the remainder is not in the network (reviewed): pieces at the box edge that only lead out of the box (one-way carriageways, the James MacDonald Bridge) cannot be driven back into it, so they are not part of the strongly connected network the rover can use and still return from; some park-road loops are mapped in OSM only as parking aisles; OSM roads the City does not list as public (University of Alberta campus streets, private drives) are excluded on purpose (`excluded_not_in_city_network` in the network metadata).
