# Managing datasets

## The dashboard

**My datasets** lists the datasets you can see: those you own, and those whose metadata a group of yours has been
granted (see [Authorizations](authorizations.md)). Administrators see every dataset. Each row shows the title, the
organization, the author, the **Access** (**Open**, **Restricted** or **Not configured**), the recurrence, whether it is
a reference dataset, and the creation date.

From the dashboard you can:

- search by title, and filter by organization, author, access, recurrence or reference dataset
- open a dataset to edit it; a dataset whose metadata you can only read is marked **Read only** and can't be opened
- resume a dataset whose import was not finished, marked **Ingestion to configure**
- **View** the published record in the catalogue
- **Delete** a dataset you own

## The dataset pages

An opened dataset has a sidebar with its pages, and **Reconfigure dataset** at the bottom:

- **Metadata sheet**: the GeoNetwork record, see [Editing metadata](metadata.md).
- **Recurrence**: the [recurring refresh](#recurring-refresh).
- **Access rights**: see [Authorizations](authorizations.md).
- **Events**: each staging and processing run, manual or scheduled, with its status (**Queued**, **Running**,
  **Success**, **Warning** or **Error**), start, end and duration; **Download the logs** of a run to see what went
  wrong.
- **Reconfigure dataset**: change the source or the transformation, see
  [Reconfiguring a dataset](importing_data.md#reconfiguring-a-dataset).

Only the dataset's owner and administrators see **Recurrence**, **Access rights**, **Events** and
**Reconfigure dataset**; the other users with write access edit the metadata only.

## Recurring refresh

A dataset can be refreshed automatically from its source. Available presets:

- Every minute *(asks for confirmation; mainly for testing)*
- Every hour
- Every day
- Every week, on Monday
- Every month, on the 1st
- Every year, on January 1st

Except for the hourly and every-minute presets, the run happens at an hour set for the whole platform.

On each run, Datafeeder fetches the data again from the dataset's source and applies its transformation again, so the
published layer stays in sync with the source without manual intervention. In the metadata, only the data publication
date is updated.

A recurring refresh needs a source Datafeeder can fetch again: a remote file, an FTP server, a copied database table or
an OGC service. It is not available for a file uploaded from your machine, an empty dataset or a direct access dataset,
nor on a platform running without Airflow.

## Reference datasets

A dataset marked as a reference dataset can be [joined](importing_data.md#2-configure-the-dataset) to another dataset
during its import, to add some of its columns. The flag is set in the metadata sheet by a GeoNetwork administrator, on
a dataset that has data.

## Deleting a dataset

**Delete**, on the dashboard, is available to the dataset's owner and to administrators. It removes:

- the GeoServer layer and its access rules
- the GeoNetwork metadata record
- the data tables
- the dataset and its schedule, if any

A direct access dataset only loses its layer: the source table is left untouched.

There is no undo: importing the same source again creates a new dataset. If a step fails (GeoServer or GeoNetwork
unreachable, for instance), the dataset is deleted anyway and what could not be removed is left behind; the platform
administrator can clean it up.
