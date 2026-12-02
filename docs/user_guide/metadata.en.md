# Editing metadata

Every dataset has a GeoNetwork metadata record: created when the data is processed, or at once for an
[empty](importing_data.md#empty-datasets) or a direct access dataset. The **Metadata sheet** of a dataset lets you fill
in and edit that record without leaving Datafeeder. Until a newly imported dataset is processed, it shows the progress
instead.

It embeds the record editor of `geonetwork-ui`, so the fields and validation are the ones of the GeoNetwork catalogue:
title, abstract, keywords, contacts, spatial extent, etc. The editor has three sections: **Dataset description**,
**Resources** and **Information for use**; **Save**, in the sidebar, saves the record.

**Resources** holds the attribute catalogue (the description of each column) and the annexes (documents attached to the
record). The links to the data (the layer's WMS, WFS and OGC API Features services on GeoServer) are added by Datafeeder and
are not edited here.

Changing the title also renames the dataset in Datafeeder and the layer title on GeoServer.

**View record in catalogue** opens the published record in the GeoNetwork catalogue.

The owner of a dataset, administrators and the groups granted **Write** on its metadata (see
[Authorizations](authorizations.md)) can edit it.
