import {
  Component,
  computed,
  inject,
  signal,
  WritableSignal
} from '@angular/core'
import { DatePipe } from '@angular/common'
import { Router } from '@angular/router'
import { NgIconComponent, provideIcons } from '@ng-icons/core'
import { TranslatePipe, TranslateService } from '@ngx-translate/core'
import {
  debounceTime,
  distinctUntilChanged,
  firstValueFrom,
  map,
  startWith
} from 'rxjs'
import {
  takeUntilDestroyed,
  toObservable,
  toSignal
} from '@angular/core/rxjs-interop'
import { MatDialog } from '@angular/material/dialog'
import {
  Choice,
  ConfirmationDialogComponent,
  DropdownMultiselectComponent
} from 'geonetwork-ui'
import { Api } from '../../core/api/api'
import { ApiCacheStore } from '../../core/stores/api-cache.store'
import {
  deleteIntegrityLinkIngestionIntegrityLinkIntegrityLinkIdDelete,
  listIntegrityLinkAccessLevelsIngestionIntegrityLinksAccessLevelsGet,
  listIntegrityLinkOrganizationsIngestionIntegrityLinksOrganizationsGet,
  listIntegrityLinkOwnersIngestionIntegrityLinksOwnersGet,
  listIntegrityLinkRecurrencesIngestionIntegrityLinksRecurrencesGet,
  listIntegrityLinksIngestionIntegrityLinksGet
} from '../../core/api/functions'
import {
  IntegrityLinkListItem,
  IntegrityLinkSortField,
  LastRunStatus,
  PublicAccess,
  RecurrencePreset,
  SortOrder
} from '../../core/api/models'
import { LAST_RUN_STATUS } from '../../core/api/models/last-run-status-array'
import {
  iconoirPlus,
  iconoirChatBubbleWarning,
  iconoirTrash,
  iconoirRefreshCircle,
  iconoirOpenNewWindow,
  iconoirBadgeCheck
} from '@ng-icons/iconoir'
import { matExpandLess, matExpandMore } from '@ng-icons/material-icons/baseline'
import { matHighlightOffOutline } from '@ng-icons/material-icons/outline'
import { SearchInputComponent } from '../../shared/components/search-input/search-input.component'
import { QuickCreationComponent } from '../../shared/components/quick-creation/quick-creation.component'
import { RecurrenceLabelPipe } from '../../shared/pipes/recurrence-label.pipe'
import { OperationToastStore } from '../../core/stores/operation-toast.store'
import {
  EMPTY_IMPORT_TYPE,
  DIRECT_ACCESS_IMPORT_TYPE,
  PREFILLED_IMPORT_TYPE
} from '../../core/stores/integrity-link.store'
import { IntlinkNavService } from '../../core/layout/intlink-nav.service'
import { marker } from '@biesbjerg/ngx-translate-extract-marker'
import type { ImportType } from '../../core/api/models'

const NO_TABLE_IMPORT_TYPES: ImportType[] = [
  EMPTY_IMPORT_TYPE,
  PREFILLED_IMPORT_TYPE,
  DIRECT_ACCESS_IMPORT_TYPE
]

marker('integrityLinks.view')
marker('integrityLinks.visibility.open')
marker('integrityLinks.visibility.restricted')
marker('integrityLinks.visibility.unconfigured')
marker('integrityLinks.filters.reference.yes')
marker('integrityLinks.filters.reference.no')
marker('integrityLinks.filters.status.success')
marker('integrityLinks.filters.status.failed')

const DEBOUNCE_TIME = 300

type RecurrenceFilter = RecurrencePreset | 'NONE'

// A sort is always active: newest first on load, as the backend default.
const DEFAULT_SORT_BY: IntegrityLinkSortField = 'created_at'
const DEFAULT_SORT_ORDER: SortOrder = 'desc'

// Direction applied when a column becomes the active sort: A→Z for titles,
// newest first for dates. Clicking the active column reverses its direction.
const FIRST_SORT_ORDER: Record<IntegrityLinkSortField, SortOrder> = {
  title: 'asc',
  created_at: 'desc'
}

@Component({
  selector: 'app-integrity-link-list',
  imports: [
    DatePipe,
    TranslatePipe,
    NgIconComponent,
    SearchInputComponent,
    QuickCreationComponent,
    RecurrenceLabelPipe,
    DropdownMultiselectComponent
  ],
  templateUrl: './integrity-link-list.component.html',
  providers: [
    provideIcons({
      iconoirPlus,
      iconoirChatBubbleWarning,
      iconoirTrash,
      iconoirRefreshCircle,
      iconoirOpenNewWindow,
      iconoirBadgeCheck,
      matExpandLess,
      matExpandMore,
      matHighlightOffOutline
    })
  ]
})
export class IntegrityLinkListComponent {
  readonly emptyImportType = EMPTY_IMPORT_TYPE

  private api = inject(Api)
  private apiCache = inject(ApiCacheStore)
  private router = inject(Router)
  private translate = inject(TranslateService)
  private matDialog = inject(MatDialog)
  private operationToastStore = inject(OperationToastStore)
  private navService = inject(IntlinkNavService)

  integrityLinks = signal<IntegrityLinkListItem[]>([])
  loading = signal<boolean>(true)
  hasMore = signal<boolean>(false)
  total = signal<number | null>(null)
  loadingMore = signal<boolean>(false)
  searchQuery = signal('')
  selectedOrganization = signal<string[]>([])
  selectedOwner = signal<string[]>([])
  selectedAccess = signal<string[]>([])
  selectedRecurrence = signal<string[]>([])
  selectedReference = signal<string[]>([])
  selectedStatus = signal<string[]>([])
  organizationChoices = signal<Choice<string>[]>([])
  ownerChoices = signal<Choice<string>[]>([])
  private accessOptions = signal<PublicAccess[]>([])
  private recurrenceOptions = signal<RecurrenceFilter[]>([])
  sortBy = signal<IntegrityLinkSortField>(DEFAULT_SORT_BY)
  sortOrder = signal<SortOrder>(DEFAULT_SORT_ORDER)
  deleting = signal<string | null>(null)
  private nextOffset = signal(0)

  private currentLang = toSignal(
    this.translate.onLangChange.pipe(map((e) => e.lang)),
    { initialValue: this.translate.currentLang }
  )

  // gn-ui-dropdown-multiselect renders labels as-is, so translate them here;
  // depend on currentLang so labels resolve once translations are loaded.
  readonly accessChoices = computed<Choice<string>[]>(() => {
    this.currentLang()
    return this.accessOptions().map((value) => ({
      value,
      label: this.translate.instant(`integrityLinks.visibility.${value}`)
    }))
  })
  readonly recurrenceChoices = computed<Choice<string>[]>(() => {
    this.currentLang()
    return this.recurrenceOptions().map((value) => ({
      value,
      label: this.translate.instant(
        value === 'NONE' ? 'recurrence.none' : `recurrence.preset.${value}`
      )
    }))
  })

  readonly statusChoices = computed<Choice<string>[]>(() => {
    this.currentLang()
    return LAST_RUN_STATUS.map((value) => ({
      value,
      label: this.translate.instant(`integrityLinks.filters.status.${value}`)
    }))
  })

  readonly referenceChoices = computed<Choice<string>[]>(() => {
    this.currentLang()
    return [
      {
        value: 'true',
        label: this.translate.instant('integrityLinks.filters.reference.yes')
      },
      {
        value: 'false',
        label: this.translate.instant('integrityLinks.filters.reference.no')
      }
    ]
  })

  hasActiveFilters = computed(
    () =>
      this.searchQuery().length > 0 ||
      this.selectedOrganization().length > 0 ||
      this.selectedOwner().length > 0 ||
      this.selectedAccess().length > 0 ||
      this.selectedRecurrence().length > 0 ||
      this.selectedReference().length > 0 ||
      this.selectedStatus().length > 0
  )

  private filters = computed(() => ({
    search: this.searchQuery(),
    organization: this.selectedOrganization(),
    owner: this.selectedOwner(),
    access: this.selectedAccess(),
    recurrence: this.selectedRecurrence(),
    reference: this.selectedReference(),
    lastRunStatus: this.selectedStatus(),
    sortBy: this.sortBy(),
    sortOrder: this.sortOrder()
  }))

  private requestId = 0
  private choicesRequestId = 0

  constructor() {
    toObservable(this.filters)
      .pipe(
        map((filters) => JSON.stringify(filters)),
        debounceTime(DEBOUNCE_TIME),
        // emits synchronously for the initial load; the debounced first
        // toObservable emission is then dropped as a duplicate
        startWith(JSON.stringify(this.filters())),
        distinctUntilChanged(),
        takeUntilDestroyed()
      )
      .subscribe(() => {
        this.loading.set(true)
        this.loadIntegrityLinks()
      })
    this.loadFilterChoices()
  }

  private async loadFilterChoices(): Promise<void> {
    const requestId = ++this.choicesRequestId
    try {
      const [organizations, owners, accessLevels, recurrences] =
        await Promise.all([
          this.api.invoke(
            listIntegrityLinkOrganizationsIngestionIntegrityLinksOrganizationsGet,
            {}
          ),
          this.apiCache.get(
            listIntegrityLinkOwnersIngestionIntegrityLinksOwnersGet
          ),
          this.api.invoke(
            listIntegrityLinkAccessLevelsIngestionIntegrityLinksAccessLevelsGet,
            {}
          ),
          this.api.invoke(
            listIntegrityLinkRecurrencesIngestionIntegrityLinksRecurrencesGet,
            {}
          )
        ])
      if (requestId !== this.choicesRequestId) return
      this.organizationChoices.set(
        organizations.map((org) => ({ value: org.id, label: org.label }))
      )
      this.ownerChoices.set(
        owners.map((owner) => ({ value: owner.id, label: owner.label }))
      )
      this.accessOptions.set(accessLevels)
      this.recurrenceOptions.set(recurrences)
      // A deletion can remove the last dataset carrying a selected value, which
      // would leave an invisible filter that can no longer be unchecked.
      this.keepAvailable(
        this.selectedOrganization,
        organizations.map((org) => org.id)
      )
      this.keepAvailable(
        this.selectedOwner,
        owners.map((owner) => owner.id)
      )
      this.keepAvailable(this.selectedAccess, accessLevels)
      this.keepAvailable(this.selectedRecurrence, recurrences)
    } catch (error) {
      console.error('Failed to load filter choices:', error)
    }
  }

  private keepAvailable(
    selected: WritableSignal<string[]>,
    available: string[]
  ): void {
    selected.update((values) => values.filter((v) => available.includes(v)))
  }

  private async loadIntegrityLinks(append = false): Promise<void> {
    const requestId = ++this.requestId
    if (!append) {
      this.hasMore.set(false)
      this.nextOffset.set(0)
    }
    try {
      const offset = append ? this.nextOffset() : 0
      const search = this.searchQuery() || undefined
      const organization = this.selectedOrganization().length
        ? this.selectedOrganization()
        : undefined
      const owner = this.selectedOwner().length
        ? this.selectedOwner()
        : undefined
      const access = this.selectedAccess().length
        ? (this.selectedAccess() as PublicAccess[])
        : undefined
      const recurrence = this.selectedRecurrence().length
        ? (this.selectedRecurrence() as RecurrenceFilter[])
        : undefined
      const reference = this.selectedReference().length
        ? this.selectedReference().map((v) => v === 'true')
        : undefined
      const last_run_status = this.selectedStatus().length
        ? (this.selectedStatus() as LastRunStatus[])
        : undefined
      const response = await this.api.invoke(
        listIntegrityLinksIngestionIntegrityLinksGet,
        {
          offset,
          search,
          organization,
          owner,
          access,
          recurrence,
          reference,
          last_run_status,
          sort_by: this.sortBy(),
          sort_order: this.sortOrder()
        }
      )
      if (requestId !== this.requestId) return
      if (append) {
        this.integrityLinks.update((items) => [...items, ...response.items])
      } else {
        this.integrityLinks.set(response.items)
        this.total.set(response.total ?? null)
      }
      this.hasMore.set(response.has_more)
      this.nextOffset.set(response.next_offset)
    } catch (error) {
      console.error('Failed to load integrity links:', error)
    } finally {
      if (requestId === this.requestId) {
        this.loading.set(false)
        this.loadingMore.set(false)
      }
    }
  }

  sortOn(field: IntegrityLinkSortField): void {
    if (this.sortBy() !== field) {
      this.sortBy.set(field)
      this.sortOrder.set(FIRST_SORT_ORDER[field])
    } else {
      this.sortOrder.update((order) => (order === 'asc' ? 'desc' : 'asc'))
    }
  }

  sortIcon(field: IntegrityLinkSortField): string | null {
    if (this.sortBy() !== field) return null
    return this.sortOrderIcon(this.sortOrder())
  }

  // Direction the first click on an unsorted column will apply, hinted on hover.
  firstSortIcon(field: IntegrityLinkSortField): string {
    return this.sortOrderIcon(FIRST_SORT_ORDER[field])
  }

  private sortOrderIcon(order: SortOrder): string {
    return order === 'asc' ? 'matExpandLess' : 'matExpandMore'
  }

  ariaSort(field: IntegrityLinkSortField): string {
    if (this.sortBy() !== field) return 'none'
    return this.sortOrder() === 'asc' ? 'ascending' : 'descending'
  }

  loadMore(): void {
    this.loadingMore.set(true)
    this.loadIntegrityLinks(true)
  }

  isDraft(link: IntegrityLinkListItem): boolean {
    return (
      !link.has_final_table &&
      !NO_TABLE_IMPORT_TYPES.includes(link.source_import_type)
    )
  }

  onRowClick(link: IntegrityLinkListItem): void {
    if (this.isReadOnly(link)) return
    if (this.isDraft(link)) {
      this.router.navigate(['/', 'import', link.id], {
        queryParams: { step: 2 }
      })
    } else {
      this.router.navigate(['/', link.id, 'edit'])
    }
  }

  onRowKeydown(event: Event, link: IntegrityLinkListItem): void {
    // ignore Enter presses bubbling up from the action buttons
    if (event.target !== event.currentTarget) return
    this.onRowClick(link)
  }

  getCatalogueUrl(link: IntegrityLinkListItem): string | null {
    return this.navService.catalogueUrl(link.metadata_id)
  }

  onViewClick(event: Event, link: IntegrityLinkListItem): void {
    event.stopPropagation()
    this.navService.openCatalogue(link.metadata_id)
  }

  isReadOnly(link: IntegrityLinkListItem): boolean {
    return link.access_level === 'READ'
  }

  canDelete(link: IntegrityLinkListItem): boolean {
    return link.access_level === 'OWNER' || link.access_level === 'ADMIN'
  }

  async deleteIntegrityLink(event: Event, id: string): Promise<void> {
    event.stopPropagation()
    ;(event.currentTarget as HTMLElement)?.blur()
    if (this.deleting()) return
    const dialogRef = this.matDialog.open(ConfirmationDialogComponent, {
      data: {
        title: this.translate.instant('dashboard.deleteDataset'),
        message: this.translate.instant('dashboard.deleteDatasetConfirm'),
        confirmText: this.translate.instant('common.delete'),
        cancelText: this.translate.instant('common.cancel'),
        focusCancel: 'cancel'
      }
    })
    const confirmed = await firstValueFrom(dialogRef.afterClosed())
    if (!confirmed) return
    this.deleting.set(id)
    try {
      await this.api.invoke(
        deleteIntegrityLinkIngestionIntegrityLinkIntegrityLinkIdDelete,
        { integrity_link_id: id }
      )
      this.integrityLinks.update((items) => items.filter((l) => l.id !== id))
      this.total.update((total) => (total === null ? null : total - 1))
      this.apiCache.invalidate(
        listIntegrityLinkOwnersIngestionIntegrityLinksOwnersGet
      )
      this.loadFilterChoices()
    } catch (error) {
      console.error('Failed to delete integrity link:', error)
      this.operationToastStore.addError('deletion')
    } finally {
      this.deleting.set(null)
    }
  }
}
