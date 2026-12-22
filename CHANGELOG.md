# Changelog

## [Unreleased]

### Added

- Tabular JSON sources (an array of objects, not GeoJSON) are ingested like a CSV, without geometry.
  The ingestion runs `jq` on them: the Airflow and local executor images now ship it, and a
  host-run backend needs it installed.
- The import wizard says why a JSON source was rejected (not tabular, not UTF-8) instead of its generic
  message, with the Airflow and local executors.

### Changed

- Airflow bumped to 3.4.1, along with its Python client.

### Fixed

- Overlapping transformations no longer fail with `tuple concurrently updated`: the cast functions are
  created once by an Alembic migration, so the backend must be upgraded before Airflow.
- Downloaded Airflow logs include the level, the exception and its stack trace.

## [2.2.0]

Changes since [2.1.0].

### Highlights

- **Direct access databases** (#214, #220, #222, #223, #227, #230): `SOURCE_DATABASES` entries of
  type `direct_access` let users publish a table in place through GeoServer (JNDI), without copying
  it. The wizard lists the source databases and offers their schemas and tables in dropdowns.
- **Reference datasets and joins** (#185, #209, #253, #254): a dataset can be flagged as a reference
  dataset in the metadata editor, and other datasets can join it during processing. Columns added by
  a join can be renamed and filtered.
- **AI metadata generation** (#274): a button in the metadata editor generates the title, abstract,
  keywords, topics, temporal extent and attribute catalogue with an LLM, from the published table.
  Disabled by default, configured by the `AI_*` variables (see `docker/.envs-ai.example`).
- **Celery task executor** (#284): `TASK_EXECUTOR=CELERY` runs staging and processing in a Celery
  worker, and recurring re-ingestion with Celery beat, without Airflow (`make up-celery`). No task
  logs nor run history in this mode.

### Upgrade notes

- **`SOURCE_DATABASES` changed format** (#214): each entry is now an object with an explicit `type`
  (`copy` or `direct_access`) and a `connection_string`, instead of a plain SQLAlchemy URI. Entries
  also take optional `label`, `schema` and `roles` (#224, #231). See the backend configuration docs.
- **Data access rules of direct access datasets must be resynced.** These rules were saved but
  never pushed to the GeoServer ACL, so the authorizations page shows roles with data access that
  GeoServer denies. They are now synced, but only when a rule of the dataset changes. After
  upgrading, edit one data access rule of each affected dataset to push all of its rules. To list
  the affected datasets:

  ```sql
  SELECT DISTINCT l.id, l.integrity_title, l.integrity_organization
  FROM datafeeder.integrity_link l
  JOIN datafeeder.integrity_link_rules r ON r.integrity_link_id = l.id
  WHERE l.source_import_type = 'direct_access' AND r.rule_type = 'DATA';
  ```

- Final tables now get an `ogc_fid` primary key instead of `id_datafeeder` (#286). Existing tables
  keep `id_datafeeder` until they are processed again.
- The GeoNetwork proxy is no longer exposed to users (#269).

### Added

- Source databases:
  - Optional `schema` per database, preselected and locked in the wizard (#224).
  - Databases filtered by the user's geOrchestra roles; the endpoints are no longer admin-only
    (#231).
  - Staging reads from the copy database picked in the wizard, no longer always the first one
    (#229).
- Dashboard:
  - Total result count next to the filters (#206).
  - Organization column (#201), reference column and filter (#248).
  - Last ingestion status: recorded on each dataset (#266), shown as a status column (#267) and
    available as a filter (#265).
  - Sorting on the title and creation date headers (#258).
- Admin: export and import of dataset permission rules (#263), table transfer between platforms
  (#197).
- Frontend configuration loaded from `default.toml` (theme and translation overrides), replaceable
  per deployment with `CONFIG_DIRECTORY_OVERRIDE` (#194).
- geonetwork-ui translations loaded at runtime: languages other than en/fr get gn-ui's translations
  (#191).
- Feature catalog titles and descriptions can be edited in the metadata editor (gn-ui 2.11.0, #276).
- End-to-end tests on local files, and their CI (#210).

### Changed

- Airflow bumped to 3.4.0 (#255). The Airflow image is now built on `apache/airflow` slim with GDAL
  from conda-forge, about half the size of the previous one.
- The local Docker Compose stack runs Airflow in standalone mode, in a single container (#273). The
  admin account is set with `AIRFLOW_ADMIN_USERNAME` / `AIRFLOW_ADMIN_PASSWORD`.
- The local executor can run in Docker Compose (#192).
- Dashboard: owners in the filter are sorted by number of datasets (#195, #277), and the access and
  recurrence filters only offer values carried by visible datasets (#238).
- Multi-layer GeoPackages are rejected (#221).
- The reference dataset flag is saved with the metadata record (#272), and cannot be set on a
  dataset without data (#261). Joins only use reference datasets with a final table (#254).
- The recurrence tab is hidden with `TASK_EXECUTOR=LOCAL`, and the events page with `LOCAL` and
  `CELERY`, since these executors do not support them.
- Backend error keys are translated in one place in the frontend (#239).
- Nginx bumped to 1.31 (#251, #257).
- Dependabot updates are grouped into weekly PRs (#202).

### Fixed

- GeoServer layer of direct access datasets: data access rules are synced to the GeoServer ACL, the
  layer title follows the metadata title, and deleting the dataset removes its layer, its ACL rules
  and its datastore once unused (#236).
- Duplicate direct access datasets return a translated error (#262).
- Metadata is uploaded to the resolved GeoNetwork group, on creation (#259) and on overwrite (#282),
  instead of group 100.
- A dataset already holding `id_datafeeder` no longer fails at processing (#286).
- Listing DAG runs uses its `limit` and a prefix match, which sped up the dataset pages (#287).
- Column clashes when joining a table (#208).
- A reprocess import checks its joined dataset before creating anything (#240).
- The annexes section is kept in the metadata editor (#279), and the authorization headings get a
  font size (#280).
- The console batch user lookup no longer sends `fields` (#189).

### Dependencies

- Angular framework packages bumped to 20.3.34 for a security fix, and other non-major updates
  (#203), plus many Dependabot updates in the backend, ELT, frontend and e2e tests.

[2.2.0]: https://github.com/georchestra/datafeeder/compare/2.1.0...2.2.0

## [2.1.0] 

Changes since [2.0.1].

### Highlights

- **GDAL/ogr2ogr ingestion replaces geopandas** (#46): geospatial files are now loaded into PostGIS
  with `ogr2ogr`, and transformations run as SQL in PostGIS. The Airflow image is now built on a
  Debian Trixie + GDAL base image, and Python is bumped to 3.13.
- **Local task executor** (#93): `TASK_EXECUTOR=LOCAL` runs staging and processing inside the
  backend process, without Airflow. Scheduled/recurring re-ingestion is not supported in this mode.
- **Admin tools for datasets** (#168): administrators can export a dataset definition, import it on
  another platform, reassign it to another owner and/or organization (moving the table and layer
  accordingly), delete it while keeping its layer and metadata, and read staging logs.

### Added

- Dashboard filters for organization and owner (#144, #147), and for public access and recurrence
  (#145).
- `joinable-tables` and `joinable-columns` endpoints (#117).
- GeoNetwork templates chosen per group, based on the template's owner group (#120).
- Metadata online resources are added to the record once the dataset is published, and updated when
  the dataset title changes. The `mrd:MD_Distribution` section is created if missing.
- New setting `METADATA_ADMIN_DEFAULT_GROUP_NAME`: GeoNetwork group used when the metadata owner is
  an administrator.
- URL imports fall back to a GET request when the server rejects HEAD (#92).
- Shapefile encoding is read from a `.cst` sidecar file when present (#169).
- A second sample source database with tables and views for local development (#156).
- End-to-end test suite (#89) and a CI workflow running the Python and `data_manipulation` tests.
- Documentation: Kubernetes deployment, databases and their interactions, egress, local executor,
  and a documentation template (#121, #149).

### Changed

- Airflow bumped to 3.3.2, along with its Python client (#155). DAGs now set run limits and use
  deferrable tasks (#186).
- Airflow DAG callbacks go through an internal-only gateway path; `/internal` routes are excluded
  from the OpenAPI schema (#123).
- The dataset title is no longer pre-filled in the import wizard; the field gets autofocus instead
  (#142).
- i18n: topics now use ISO keys (instead of INSPIRE) aligned with the GN-UI codelist, contact role
  translations match GeoNetwork, and new association markers were added (#162).
- Node bumped to 24, Angular to the latest 20.3 patches (#179), geonetwork-ui to 2.10.2 (#135).
- The PostGIS image version is updated in Docker Compose.

### Fixed

- Fixed a crash at startup when a PostgreSQL password contains `$`. Passwords are now URL-encoded
  in the connection URIs (#116).
- Fixed GeoServer publishing for prefilled integrity links, which have no final table name (#92).
- Fixed a deadlock in the local executor on self-referential callbacks (#143).
- Shapefiles with an invalid text encoding are caught instead of failing the import (#107);
  encoding detection works again for shapefiles without a `.cpg` file.
- Ingestion:
  - ZIP archives created with the macOS Finder are accepted.
  - ZIP files are opened through GDAL's `/vsizip/`.
  - Values in the GDAL `PG:` connection string are quoted.
  - `ogr2ogr` errors are reported instead of being hidden.
  - EPSG:4326 is only forced for OGC API - Features sources.
- The spatial index is recreated after `CREATE TABLE AS` in transformations.
- The `ogr2ogr` command, which includes credentials, is no longer logged.
- HTTP downloads are streamed to disk instead of being held in memory.

### Removed

- The geopandas stack and the `chardet` dependency (#115, #154).

### Dependencies

- Many dependency updates in the backend, ELT, frontend and e2e tests, including cryptography 50,
  pyjwt 2.15, urllib3 2.8, anyio 4.14, werkzeug 3.1.9, tornado 6.5.9 and mkdocs-material 9.7.

[2.1.0]: https://github.com/georchestra/datafeeder/compare/2.0.1...2.1.0
[2.0.1]: https://github.com/georchestra/datafeeder/releases/tag/2.0.1
