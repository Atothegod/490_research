# Thai administrative boundaries

The snapshot is derived from [GeoThai boundaries v2026.12.7](https://github.com/GeoThai/boundaries/tree/v2026.12.7), from OCHA COD-AB and the Royal Thai Survey Department. See [NOTICE](NOTICE) and [LICENSE](LICENSE) for attribution and terms. Boundary shapes are CC BY 3.0 IGO. Thai names are CC BY 4.0.

The compressed JSON combines each feature from `subdistricts.geojson` with the Thai names from `districts.geojson` and `provinces.geojson`, joined on DOPA codes. Each row is `[tambon, amphoe, province, polygons]` in WGS84. Polygon and MultiPolygon geometry are both represented as a list of polygons. Coordinates and shape simplification follow the source release. A source shape covering multiple Bangkok subdistricts without a unique name has an empty tambon. Near shared boundaries the resolver returns only names common to every match.
