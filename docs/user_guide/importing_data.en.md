# Importing a dataset

From the dashboard, **Create a dataset with data** opens the import wizard; **Create a dataset without data** creates
an [empty dataset](#empty-datasets).

## 1. Choose a source

| Source                          | Description                                                                      |
|---------------------------------|----------------------------------------------------------------------------------|
| **From a local or remote file** | A file uploaded from your machine, or fetched from an HTTP(S) link (with a login if needed) |
| **From an FTP**                 | A file fetched from an FTP server (host, port, file path, username, password)    |
| **From a database**             | A table of one of the source databases configured on the platform                |
| **Service & OGC API**           | A layer of an OGC service: WFS or OGC API Features                               |

Accepted file formats: CSV, GeoJSON, GeoPackage, Parquet, GeoParquet and zipped Shapefile. The recommended maximum size
is 1 GB, and an upload must be processed within 10 minutes. The geometry of a CSV file is built from two coordinate
columns (see below): a geometry column in WKT or WKB is not supported yet.

Each source database is shown with its mode, set by the platform:

- **Copy**: the table is copied into Datafeeder and goes through the steps below like any other source.
- **Direct access**: the table is published in place, without copy. **Create the dataset** creates the dataset, its
  metadata record and its GeoServer layer at once, with no transformation step. A table can be published by one dataset
  only.

**Configure the dataset** loads the raw source as is, without any transformation, so you can check its columns,
geometry and data types before deciding how to publish them.

## 2. Configure the dataset

The next page shows the data as a table and, for geographic data, on a map, as it will be published. You can:

- give the dataset its **title** (3 to 255 characters)
- rename a column, by editing its header
- **Remove column**, to leave it out of the published data
- **Change type**: text, numeric, date or boolean
- **Filter column**: keep only the rows whose value **contains**, **is exactly** or **starts with** a given text; one
  filter per column
- set the **projection** the coordinates are in, when the source doesn't declare it or declares a wrong one; the
  coordinates are not reprojected
- build the geometry from two columns, **Longitude X** and **Latitude Y**, for a table without one
- **Join** a [reference dataset](managing_datasets.md#reference-datasets): pick the reference data, the join key on each
  side and the columns to add. Rows without a match are kept, with the added columns empty.

## 3. Publish

**Validate the dataset** writes the published table, then:

- creates the GeoNetwork metadata record of the dataset
- publishes the corresponding layer on GeoServer

The [metadata sheet](metadata.md) opens next, and shows the progress until the record is ready.

If the processing fails, the partial table is dropped so the dataset never ends up half-published; the dataset stays
on the dashboard as **Ingestion to configure**.

## Reconfiguring a dataset

**Reconfigure dataset**, at the bottom of the dataset's pages, opens the import wizard again on an existing dataset:
change the source or the transformation, then publish again. The metadata record and the authorizations are kept.

Reconfiguring a dataset that has a [recurring refresh](managing_datasets.md#recurring-refresh) turns its schedule off;
set it again afterwards.

## Empty datasets

A dataset can also be created with no data at all (**Create a dataset without data**): Datafeeder creates the dataset
and a skeleton GeoNetwork metadata record at once, with no data processing involved. This is useful to reserve a
metadata record before the data is ready. An empty dataset has no GeoServer layer, so its GeoServer authorizations,
recurrence and events are not available.
