import {
  Component,
  computed,
  DestroyRef,
  effect,
  inject,
  signal,
  TemplateRef,
  untracked,
  viewChild
} from '@angular/core'
import { takeUntilDestroyed } from '@angular/core/rxjs-interop'
import { MatButtonToggleModule } from '@angular/material/button-toggle'
import { NgIconComponent, provideIcons } from '@ng-icons/core'
import { ActivatedRoute, Router } from '@angular/router'
import {
  iconoirMap,
  iconoirNavArrowDown,
  iconoirNavArrowUp,
  iconoirTable,
  iconoirWarningTriangle,
  iconoirXmark
} from '@ng-icons/iconoir'
import { FormsModule } from '@angular/forms'
import { TranslatePipe, TranslateService } from '@ngx-translate/core'
import { ButtonComponent, SpinningLoaderComponent } from 'geonetwork-ui'
import {
  Subject,
  catchError,
  debounceTime,
  from,
  groupBy,
  interval,
  lastValueFrom,
  mergeMap,
  of,
  switchMap,
  takeWhile,
  throwError,
  timeout
} from 'rxjs'
import { marker } from '@biesbjerg/ngx-translate-extract-marker'
import { Api } from '../../../core/api/api'
import {
  createDirectAccessDatasetIngestionIntegrityLinkDirectAccessPost,
  getStagingMetadataIngestionStagingIntegrityLinkIdMetadataGet,
  getStagingPreviewIngestionStagingIntegrityLinkIdPreviewGet,
  getDagRunStatusAirflowDagsDagIdRunsDagRunIdStatusGet,
  getDagRunNoteAirflowDagsDagIdRunsDagRunIdNoteGet,
  getDagRunLogsAirflowDagsDagIdRunsDagRunIdLogsGet,
  submitStagingIngestionStagingPost,
  processStagingDataIngestionProcessPost,
  editStagingMetadataIngestionStagingIntegrityLinkIdMetadataPut,
  editStagingIngestionStagingIntegrityLinkIdPut
} from '../../../core/api/functions'
import type {
  ColumnConfig,
  TaskStatus,
  ForceProjection,
  JoinConfig,
  JoinedColumn,
  StagingResponse,
  StagingMetadataResponse,
  StagingPreviewResponse
} from '../../../core/api/models'
import type { SourceData } from '../data-source-selector/data-source-selector.component'
import { DataSourceSelectorComponent } from '../data-source-selector/data-source-selector.component'
import { downloadTextBlob } from '../../utils/download.util'
import { errorDetailKey } from '../../../core/http/http-error.util'
import { DatasetTitleComponent } from '../dataset-title/dataset-title.component'
import { DatasetConfigurationComponent } from '../dataset-configuration/dataset-configuration.component'
import type {
  ColumnAction,
  CastType
} from '../column-action-menu/column-action-menu.component'
import type { ColumnFilter } from '../../../core/api/models/column-filter'
import {
  DatasetPreviewTableComponent,
  joinColumnId,
  outputName
} from '../dataset-preview-table/dataset-preview-table.component'
import { DatasetJoinComponent } from '../dataset-join/dataset-join.component'
import { DatasetPreviewMapComponent } from '../dataset-preview-map/dataset-preview-map.component'
import { UiAlertBoxComponent } from '../ui-alert-box/ui-alert-box.component'
import { TechnicalInfoButtonComponent } from '../technical-info-button/technical-info-button.component'
import { IntegrityLinkStore } from '../../../core/stores/integrity-link.store'
import { SettingsService } from '../../../core/settings/settings.service'
import { SourceDatabaseStore } from '../../../core/stores/source-database.store'
import { FooterService } from '../../../core/layout/footer.service'

// Error keys returned by the backend
marker('i18nerror.transformation.geometry_creation_failed')
marker('i18nerror.transformation.columns_both_required')
marker('i18nerror.transformation.projection_application_failed')
marker('i18nerror.sync.geonetwork')
marker('i18nerror.join.unavailable')
marker('i18nerror.directAccess.tableAlreadyPublished')
marker('i18nerror.directAccess.layerNameTaken')
marker('import.metadataPublication.error')
marker('import.dataSource.generateMetadataWithAi')
marker('import.dataSource.generateMetadataWithAi.hint')
marker('import.dataSource.ai.addContext')
marker('import.dataSource.ai.editContext')
marker('import.dataSource.ai.context.title')
marker('import.dataSource.ai.context.optional')
marker('import.dataSource.ai.context.placeholder')

const POLL_INTERVAL_MS = 500
const MAX_POLL_TIME_MS = 120000
const DB_URI_PREFIX = 'db://'

/* eslint-disable no-unused-vars */
const enum ImportStatus {
  QUEUED = 'queued',
  RUNNING = 'running',
  SUCCESS = 'success',
  FAILED = 'failed'
}
/* eslint-enable no-unused-vars */

export interface ImportWizardData {
  source: SourceData
}

@Component({
  selector: 'app-data-import-wizard',
  host: { class: 'flex-1 min-h-0 block' },
  imports: [
    FormsModule,
    MatButtonToggleModule,
    NgIconComponent,
    ButtonComponent,
    SpinningLoaderComponent,
    DataSourceSelectorComponent,
    DatasetTitleComponent,
    DatasetConfigurationComponent,
    TranslatePipe,
    DatasetPreviewTableComponent,
    DatasetPreviewMapComponent,
    DatasetJoinComponent,
    UiAlertBoxComponent,
    TechnicalInfoButtonComponent
  ],
  templateUrl: './data-import-wizard.component.html',
  styleUrls: ['./data-import-wizard.component.scss'],
  providers: [
    provideIcons({
      iconoirMap,
      iconoirNavArrowDown,
      iconoirNavArrowUp,
      iconoirTable,
      iconoirWarningTriangle,
      iconoirXmark
    })
  ]
})
export class DataImportWizardComponent {
  private api = inject(Api)
  private translate = inject(TranslateService)
  private router = inject(Router)
  private route = inject(ActivatedRoute)
  private footerService = inject(FooterService)
  private destroyRef = inject(DestroyRef)
  private settingsService = inject(SettingsService)

  readonly footerTpl = viewChild<TemplateRef<unknown>>('footerTpl')
  readonly titleConfig = viewChild<DatasetTitleComponent>('titleConfig')
  readonly previewTable = viewChild(DatasetPreviewTableComponent)

  private renameSubject = new Subject<{
    originalName: string
    newName: string
    joined?: boolean
  }>()

  integrityLinkStore = inject(IntegrityLinkStore)
  sourceDatabaseStore = inject(SourceDatabaseStore)

  isDirectAccess = computed(() => {
    const source = this.importData()?.source
    return (
      source?.type === 'database' &&
      this.sourceDatabaseStore.find(source.dbKey)?.type === 'direct_access'
    )
  })

  private selectedDbKey = computed(() => {
    const source = this.importData()?.source
    return source?.type === 'database' ? source.dbKey ?? '' : ''
  })

  aiMetadataEnabled = computed(() => {
    const features =
      this.settingsService.getSetting<string[]>('enabled_features')
    return features?.includes('ai_metadata') ?? false
  })

  initialDatabaseSource = computed(() => {
    const link = this.integrityLinkStore.integrityLink()
    if (
      link?.source_import_type === 'database' &&
      link?.source_url?.startsWith(DB_URI_PREFIX)
    ) {
      // format: db://{db_key}/{schema}/{table}
      const parts = link.source_url
        .substring(DB_URI_PREFIX.length)
        .split('/', 3)
      if (parts.length === 3) {
        return { key: parts[0], schema: parts[1], table: parts[2] }
      }
    }
    return null
  })

  initialApiSource = computed(() => {
    const link = this.integrityLinkStore.integrityLink()
    if (
      link?.source_import_type === 'api' &&
      link?.source_url &&
      link?.source_layer
    ) {
      return {
        url: link.source_url,
        layerName: link.source_layer,
        protocol: link.source_protocol ?? 'wfs'
      }
    }
    return null
  })

  selectedTabIndex = signal(0)
  importData = signal<ImportWizardData>(null)

  importing = signal(false)
  polling = signal(false)
  importError = signal<string | null>(null)
  metadata = signal<StagingMetadataResponse | null>(null)
  preview = signal<StagingPreviewResponse | null>(null)
  previewError = signal<string | null>(null)
  previewErrorExtent = signal<string | null>(null)
  previewLoading = signal<boolean>(false)
  dagRunInfo = signal<{ dag_id: string; dag_run_id: string } | null>(null)
  // ?debug query param: allows downloading Airflow logs of a failed staging run
  debugMode = this.route.snapshot.queryParamMap.get('debug') !== null
  failedDagRun = signal<{ dag_id: string; dag_run_id: string } | null>(null)
  processing = signal(false)
  validationError = signal<string | null>(null)
  previewTabIndex = signal(0)
  hasExtentError = signal(false)
  generateMetadataWithAi = signal(false)
  aiContextOpen = signal(false)
  aiContext = signal('')

  columnConfigs = signal<ColumnConfig[]>([])
  forceProjection = signal<ForceProjection | null>(null)
  configSaving = signal(false)

  join = signal<JoinConfig | null>(null)
  joinOpen = signal(false)
  // Mirrors joined_column_clashes in the backend: excluded columns free their
  // name, id_datafeeder is the primary key of the final table, geom is only for
  // the joined geometry and is taken by a point built from X/Y.
  joinClashes = computed(() => {
    const taken = this.columnConfigs()
      .filter((col) => !col.excluded)
      .map(outputName)
    taken.push('id_datafeeder')
    const projection = this.forceProjection()
    if (projection?.x_column && projection.y_column) taken.push('geom')
    const clashes: string[] = []
    for (const col of this.join()?.columns ?? []) {
      const name = outputName(col)
      const renamedToGeom = name === 'geom' && col.original_name !== 'geom'
      if (taken.includes(name) || renamedToGeom) clashes.push(col.original_name)
      taken.push(name)
    }
    return clashes
  })

  columnNameErrors = signal<Set<string>>(new Set())
  hasColumnNameError = computed(
    () => this.columnNameErrors().size > 0 || this.joinClashes().length > 0
  )

  isGeographicData = computed(() => {
    const preview = this.preview()
    return preview?.is_geographic === true && preview?.geojson != null
  })

  geojsonData = computed(() => this.preview()?.geojson ?? null)

  errorTitle = computed(() => this.translate.instant('import.dataSource.error'))

  submitTitleForm(): void {
    this.titleConfig()?.submitForm()
  }

  constructor() {
    const stepParam = Number(this.route.snapshot.queryParamMap.get('step') ?? 1)
    const initialTab = stepParam === 2 ? 1 : 0
    this.selectedTabIndex.set(initialTab)
    this.handleIntegrityLinkLoadError()
    this.sourceDatabaseStore.load()
    effect(() => {
      const key = this.selectedDbKey()
      untracked(() =>
        this.sourceDatabaseStore.loadSchemas(key).catch(() =>
          this.importError.set(
            this.translate.instant('import.dataSource.database.unreachable', {
              key
            })
          )
        )
      )
    })

    this.destroyRef.onDestroy(() => this.footerService.setContent(null))

    effect(() => {
      const tpl = this.footerTpl()
      untracked(() => this.footerService.setContent(tpl ?? null))
    })

    // Debounced per column: typing in another header must not drop a rename.
    this.renameSubject
      .pipe(
        groupBy(({ originalName, joined }) =>
          joined ? joinColumnId(originalName) : originalName
        ),
        mergeMap((renames) => renames.pipe(debounceTime(400))),
        takeUntilDestroyed()
      )
      .subscribe(({ originalName, newName, joined }) => {
        if (joined) {
          this.updateJoinColumn(originalName, { new_name: newName })
        } else {
          this.columnConfigs.update((cols) =>
            cols.map((col) =>
              col.original_name === originalName
                ? { ...col, new_name: newName }
                : col
            )
          )
        }
        this.saveConfigAndRefresh()
      })

    // NOTE: any signal read inside an effect body without untracked() creates a
    // subscription that re-triggers the effect. Keep side-effect logic here to
    // deliberately tracked signals (tabIndex, linkId) and wrap any incidental
    // reads in untracked() to prevent unintended re-execution.
    effect(async () => {
      const tabIndex = this.selectedTabIndex()
      const linkId = this.integrityLinkStore.intlinkId()

      if (tabIndex === 1 && linkId) {
        if (!this.metadata() && !this.preview()) {
          const metadata = await this.refreshMetadata(linkId)
          if (metadata) {
            this.columnConfigs.set(metadata.columns)
            this.forceProjection.set(metadata.force_projection ?? null)
            this.join.set(metadata.join ?? null)
          }
          await this.refreshPreview(linkId, false)
        }
      }
    })

    effect(() => {
      if (this.hasExtentError()) {
        this.previewErrorExtent.set(
          this.translate.instant('import.dataSource.error.extent')
        )
      } else {
        this.previewErrorExtent.set(null)
      }
    })
  }

  private handleIntegrityLinkLoadError(): void {
    const loadError = this.integrityLinkStore.loadError()
    if (loadError) {
      console.log(`Dataset load error: ${loadError}`)
      this.importError.set(
        this.translate.instant('import.dataSource.genericError')
      )
      this.integrityLinkStore.loadError.set(null)
    }
  }

  validFtp(source: SourceData): boolean {
    return (
      !!source.ftpHost &&
      !!source.ftpPort &&
      !!source.ftpPath &&
      !!source.username &&
      !!source.password
    )
  }

  validSource = computed(() => {
    const source = this.importData()?.source
    if (!source) return false

    return (
      (source.type === 'file' && !!source.file) ||
      (source.type === 'url' && !!source.url) ||
      (source.type === 'ftp' && this.validFtp(source)) ||
      (source.type === 'database' &&
        !!this.sourceDatabaseStore.find(source.dbKey) &&
        !!source.dbSchema?.trim() &&
        !!source.dbTable?.trim() &&
        (!this.isDirectAccess() || !!source.dbTitle?.trim())) ||
      (source.type === 'api' &&
        !!source.serviceUrl?.trim() &&
        !!source.layerName?.trim())
    )
  })

  onConfigChanged(config: { projection: string; colX: string; colY: string }) {
    this.forceProjection.set({
      type: config.projection || null,
      x_column: config.colX || null,
      y_column: config.colY || null
    })
    this.saveConfigAndRefresh()
  }

  onColumnActionRequested(event: {
    originalName: string
    action: ColumnAction
  }): void {
    const { originalName, action } = event
    if (action === 'remove') {
      this.columnConfigs.update((cols) =>
        cols.map((col) =>
          col.original_name === originalName
            ? { ...col, excluded: !col.excluded }
            : col
        )
      )
      this.saveConfigAndRefresh()
    }
  }

  onColumnRenameRequested(event: {
    originalName: string
    newName: string
  }): void {
    this.renameSubject.next(event)
  }

  onColumnTypeChangeRequested(event: {
    originalName: string
    type: CastType | null
  }): void {
    const { originalName, type } = event
    this.columnConfigs.update((cols) =>
      cols.map((col) =>
        col.original_name === originalName
          ? { ...col, cast_type: type ?? undefined }
          : col
      )
    )
    this.saveConfigAndRefresh()
  }

  onColumnFilterChangeRequested(event: {
    originalName: string
    filter: ColumnFilter | null
  }): void {
    const { originalName, filter } = event
    this.columnConfigs.update((cols) =>
      cols.map((col) =>
        col.original_name === originalName
          ? { ...col, filter: filter ?? undefined }
          : col
      )
    )
    this.saveConfigAndRefresh()
  }

  onJoinColumnRenameRequested(event: {
    originalName: string
    newName: string
  }): void {
    this.renameSubject.next({ ...event, joined: true })
  }

  onJoinColumnFilterChangeRequested(event: {
    originalName: string
    filter: ColumnFilter | null
  }): void {
    this.updateJoinColumn(event.originalName, {
      filter: event.filter ?? undefined
    })
    this.saveConfigAndRefresh()
  }

  private updateJoinColumn(
    originalName: string,
    changes: Partial<JoinedColumn>
  ): void {
    this.join.update(
      (join) =>
        join && {
          ...join,
          columns: (join.columns ?? []).map((col) =>
            col.original_name === originalName ? { ...col, ...changes } : col
          )
        }
    )
  }

  // The join is only persisted once a column is added, so a change is saved
  // when columns were or are now part of the join.
  onJoinChange(join: JoinConfig): void {
    const before = this.join()?.columns?.length ?? 0
    const after = join.columns?.length ?? 0
    this.dropRemovedJoinColumnErrors(join)
    this.join.set(join)
    if (before || after) this.saveConfigAndRefresh()
    if (after > before) this.previewTable()?.scrollToEnd()
  }

  // The header of a removed joined column is gone and cannot clear its error.
  private dropRemovedJoinColumnErrors(next: JoinConfig): void {
    const kept = (next.columns ?? []).map((col) => col.original_name)
    const removed = (this.join()?.columns ?? []).filter(
      (col) => !kept.includes(col.original_name)
    )
    if (!removed.length) return
    this.columnNameErrors.update((errors) => {
      const remaining = new Set(errors)
      removed.forEach((col) =>
        remaining.delete(joinColumnId(col.original_name))
      )
      return remaining
    })
  }

  // Clashing columns are left out, like an invalid rename is never sent.
  private joinPayload(): JoinConfig | null {
    const join = this.join()
    const clashes = this.joinClashes()
    const columns = (join?.columns ?? []).filter(
      (col) => !clashes.includes(col.original_name)
    )
    return join?.source_column && join.target_column && columns.length
      ? { ...join, columns }
      : null
  }

  onSourceChanged(data: SourceData) {
    this.importError.set(null)
    this.importData.update((current) => ({
      ...current,
      source: data
    }))
  }

  cantSubmitDataset() {
    return !this.validSource() || this.importing() || this.polling()
  }

  onColumnNameValidationErrorChanged(event: {
    originalName: string
    error: string | null
  }): void {
    this.columnNameErrors.update((s) => {
      const next = new Set(s)
      if (event.error) {
        next.add(event.originalName)
      } else {
        next.delete(event.originalName)
      }
      return next
    })
  }

  async onSubmitDataset() {
    if (this.isDirectAccess()) {
      await this.createDirectAccessDataset()
    } else {
      await this.configureCopyDataset()
    }
  }

  async createDirectAccessDataset() {
    const source = this.importData().source
    this.importError.set(null)
    this.importing.set(true)

    try {
      const link = await this.api.invoke(
        createDirectAccessDatasetIngestionIntegrityLinkDirectAccessPost,
        {
          body: {
            db_key: source.dbKey!,
            schema_name: source.dbSchema!.trim(),
            table_name: source.dbTable!.trim(),
            title: source.dbTitle?.trim() || null
          }
        }
      )
      this.router.navigate([link.id, 'edit'])
    } catch (error) {
      this.importError.set(
        this.translate.instant(
          errorDetailKey(error, 'import.dataSource.genericError')
        )
      )
    } finally {
      this.importing.set(false)
    }
  }

  async configureCopyDataset() {
    this.importError.set(null)
    this.failedDagRun.set(null)
    this.importing.set(true)
    this.metadata.update(() => null)
    this.preview.update(() => null)
    this.columnNameErrors.set(new Set())

    try {
      const importResponse = await this.createImportRequest()

      this.integrityLinkStore.setAndLoadIntegrityLink(
        importResponse.integrity_link_id
      )
      this.dagRunInfo.set({
        dag_id: importResponse.dag_id,
        dag_run_id: importResponse.dag_run_id
      })
      this.importing.set(false)
      this.polling.set(true)

      await this.pollImportStatus(
        importResponse.dag_id,
        importResponse.dag_run_id
      )

      this.selectedTabIndex.set(1)
      this.previewTabIndex.set(0)
    } catch (error) {
      console.log(error)
      this.importError.set(
        this.translate.instant('import.dataSource.genericError')
      )
      if (this.polling()) {
        this.failedDagRun.set(this.dagRunInfo())
      }

      if (!this.integrityLinkStore.integrityLink()?.last_retrieval_timestamp) {
        this.integrityLinkStore.clearIntegrityLink()
      }
    } finally {
      this.importing.set(false)
      this.polling.set(false)
    }
  }

  async downloadFailedDagRunLogs() {
    const run = this.failedDagRun()
    if (!run) return
    try {
      const logs = await this.api.invoke(
        getDagRunLogsAirflowDagsDagIdRunsDagRunIdLogsGet,
        run
      )
      downloadTextBlob(logs, `logs_${run.dag_id}_${run.dag_run_id}.txt`)
    } catch (error) {
      console.error('Failed to fetch DAG run logs:', error)
    }
  }

  private async createImportRequest(): Promise<StagingResponse> {
    const source = this.importData().source
    const integrityLinkId = this.integrityLinkStore.intlinkId()

    let body: any
    if (source.type === 'file') {
      if (!source.file) {
        throw new Error('Missing file')
      }

      body = {
        type: 'file',
        file: source.file
      }
    } else if (source.type === 'url') {
      if (!source.url) {
        throw new Error('Missing URL')
      }

      body = {
        type: 'url',
        url: source.url,
        username: source.authEnabled ? source.username.trim() : null,
        password: source.authEnabled ? source.password.trim() : null,
        auth_enabled: source.authEnabled
      }
    } else if (source.type === 'ftp') {
      if (!this.validFtp(source)) {
        throw new Error('Missing FTP fields')
      }

      body = {
        type: 'ftp',
        ftp_host: source.ftpHost.trim(),
        ftp_port: source.ftpPort,
        ftp_path: source.ftpPath.trim(),
        username: source.username.trim(),
        password: source.password.trim()
      }
    } else if (source.type === 'database') {
      body = {
        type: 'database',
        db_key: source.dbKey,
        db_schema: source.dbSchema?.trim() || '',
        db_table: source.dbTable?.trim() || ''
      }
    } else if (source.type === 'api') {
      body = {
        type: 'api',
        service_url: source.serviceUrl?.trim() || '',
        layer_name: source.layerName?.trim() || '',
        service_protocol: source.serviceProtocol?.trim() || 'wfs'
      }
    } else {
      throw new Error('Unsupported source type')
    }

    if (integrityLinkId) {
      return await this.api.invoke(
        editStagingIngestionStagingIntegrityLinkIdPut,
        {
          integrity_link_id: integrityLinkId,
          body
        }
      )
    } else {
      return await this.api.invoke(submitStagingIngestionStagingPost, {
        body
      })
    }
  }

  private async pollImportStatus(
    dagId: string,
    dagRunId: string
  ): Promise<void> {
    await lastValueFrom(
      interval(POLL_INTERVAL_MS).pipe(
        switchMap(() =>
          this.api.invoke(
            getDagRunStatusAirflowDagsDagIdRunsDagRunIdStatusGet,
            {
              dag_id: dagId,
              dag_run_id: dagRunId
            }
          )
        ),
        takeWhile(
          (response: TaskStatus) =>
            response === ImportStatus.QUEUED ||
            response === ImportStatus.RUNNING,
          true
        ),
        timeout(MAX_POLL_TIME_MS),
        catchError((error) => {
          if (error.name === 'TimeoutError') {
            return throwError(() => new Error('Import polling timed out'))
          }
          return throwError(() => error)
        }),
        switchMap((response: TaskStatus) => {
          if (response === ImportStatus.FAILED) {
            return from(
              this.api.invoke(
                getDagRunNoteAirflowDagsDagIdRunsDagRunIdNoteGet,
                { dag_id: dagId, dag_run_id: dagRunId }
              )
            ).pipe(
              catchError(() => of(null)),
              switchMap((note) =>
                throwError(() => new Error(note ?? 'DAG run failed'))
              )
            )
          }
          return of(response)
        })
      )
    )
  }

  private async saveConfigAndRefresh(): Promise<void> {
    const linkId = this.integrityLinkStore.intlinkId()
    if (!linkId) return

    this.configSaving.set(true)
    try {
      const updatedMetadata = await this.api.invoke(
        editStagingMetadataIngestionStagingIntegrityLinkIdMetadataPut,
        {
          integrity_link_id: linkId,
          body: {
            columns: this.columnConfigs(),
            title: this.metadata()?.title ?? '',
            file_type: this.metadata()?.file_type ?? null,
            force_projection: this.forceProjection(),
            join: this.joinPayload()
          }
        }
      )
      this.metadata.set(updatedMetadata)
      this.columnConfigs.set(updatedMetadata.columns)
    } catch (error) {
      this.previewError.set(
        this.translate.instant(
          errorDetailKey(error, 'import.dataSource.unknownError')
        )
      )
      return
    } finally {
      this.configSaving.set(false)
    }

    await this.refreshPreview(linkId, false)
  }

  private async refreshMetadata(
    integrityLinkId: string
  ): Promise<StagingMetadataResponse> {
    const metadata = await this.api.invoke(
      getStagingMetadataIngestionStagingIntegrityLinkIdMetadataGet,
      {
        integrity_link_id: integrityLinkId
      }
    )

    this.metadata.set(metadata)

    return metadata
  }

  private async refreshPreview(
    integrityLinkId: string,
    raw: boolean
  ): Promise<void> {
    if (!raw) this.previewLoading.set(true)
    try {
      const preview = await lastValueFrom(
        from(
          this.api.invoke(
            getStagingPreviewIngestionStagingIntegrityLinkIdPreviewGet,
            {
              integrity_link_id: integrityLinkId,
              limit: 10,
              raw,
              include_excluded: true
            }
          )
        ).pipe(timeout(5000))
      )
      this.preview.set(preview)
      if (!raw) this.previewError.set(null)
    } catch (error) {
      if (!raw) {
        this.previewError.set(
          this.translate.instant(
            errorDetailKey(error, 'import.dataSource.unknownError')
          )
        )
        this.previewTabIndex.set(0)
        await this.refreshPreview(integrityLinkId, true)
      }
    } finally {
      if (!raw) this.previewLoading.set(false)
    }
  }

  onTitleChanged(title: string) {
    this.metadata.update((m) => (m ? { ...m, title } : m))
  }

  async onValidateDataset(title: string) {
    this.validationError.set(null)
    this.processing.set(true)

    try {
      await this.api.invoke(processStagingDataIngestionProcessPost, {
        body: {
          integrity_link_id: this.integrityLinkStore.intlinkId()!,
          title: title,
          generate_metadata_with_ai: this.generateMetadataWithAi(),
          ...(this.aiContext().trim()
            ? { extra_context: this.aiContext().trim() }
            : {})
        }
      })

      this.processing.set(false)
      this.router.navigate([this.integrityLinkStore.intlinkId(), 'edit'])
    } catch (error) {
      this.validationError.set(
        this.translate.instant(
          errorDetailKey(error, 'import.dataSource.validationError')
        )
      )
      this.processing.set(false)
    }
  }
}
