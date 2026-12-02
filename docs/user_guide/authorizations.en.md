# Authorizations

The **Access rights** page of a dataset controls who can access its metadata record and its published layer,
independently of each other:

- **GeoNetwork authorizations** apply to the metadata record, and to the dataset in Datafeeder.
- **GeoServer authorizations** apply to the published layer. They are not available for an empty dataset, which has no
  layer.

For each side, you can:

- set public access to **Public** or **Restricted**
- grant **Read** or **Write** to specific groups: organizations listed on GeoNetwork for the metadata, roles listed on
  GeoServer for the layer

Changes apply immediately: each change is sent to GeoNetwork or GeoServer right away.

The GeoNetwork authorizations also decide who sees the dataset in Datafeeder: a group granted **Read** on the metadata
sees the dataset on the dashboard as **Read only**; a group granted **Write** can edit its [metadata](metadata.md).

Only the dataset's owner and administrators can change its authorizations. A new dataset is not public until its owner
makes it so; the dashboard shows it as **Not configured** until then.

!!! note "GeoServer global rules"

    Restricting a layer has no effect if GeoServer grants read access to everyone globally (a `*.*.r = *` rule).
