# Administration

Platform administrators see and edit every dataset, whoever owns it.

## From the backend API

A few operations have no screen yet and are done through the backend's internal API, under
`/datafeeder-backend/internal/ingestion/integrity-link/`:

- **Replication** to another platform: `GET {id}/export` on the source platform, `POST import` on the target one, after
  copying the metadata record. The dataset is attached to the copied table, or ingested again from its source when the
  table is missing (not for an uploaded file). The authorizations are not copied.
- **Reassignment** to another owner and, optionally, another organization: `PUT {id}/ownership`. A new organization
  moves the table and the layer to its schema and workspace, and updates the record's links.
- **Deletion** keeping the published data: `DELETE {id}` keeps the layer, the table and the metadata record unless
  `delete_layer=true` or `delete_metadata=true` is given.

A dataset can also reference a layer and a record that already exist on the platform, without any data processing
(a *prefilled* dataset): `POST /datafeeder-backend/ingestion/integrity-link/prefilled`. Its recurrence and events are not
available.
