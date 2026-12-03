import { provideHttpClient } from '@angular/common/http'
import {
  HttpTestingController,
  provideHttpClientTesting
} from '@angular/common/http/testing'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideRouter, Router } from '@angular/router'
import { MatDialog } from '@angular/material/dialog'
import { of } from 'rxjs'
import { TranslateMessageFormatCompiler } from 'ngx-translate-messageformat-compiler'
import { TranslateTestingModule } from '../../shared/testing/translate-testing.module'
import { ApiConfiguration } from '../../core/api/api-configuration'
import { IntegrityLinkListItem } from '../../core/api/models'
import { IntlinkNavService } from '../../core/layout/intlink-nav.service'
import { IntegrityLinkListComponent } from './integrity-link-list.component'

describe('IntegrityLinkListComponent', () => {
  let httpMock: HttpTestingController
  let router: Router
  let matDialog: { open: ReturnType<typeof vi.fn> }
  let navService: {
    catalogueUrl: ReturnType<typeof vi.fn>
    openCatalogue: ReturnType<typeof vi.fn>
  }

  // Mock data helper function
  const createMockItem = (
    id: string,
    accessLevel: string | null = 'OWNER',
    hasFinalTable: boolean = true,
    sourceImportType: string = 'url'
  ): IntegrityLinkListItem => ({
    id,
    integrity_title: `Link ${id}`,
    integrity_owner: 'owner',
    integrity_organization: 'org',
    source_import_type:
      sourceImportType as IntegrityLinkListItem['source_import_type'],
    staging_table_name: `staging_${id}`,
    source_url: 'https://example.com/data.csv',
    source_file_name: null,
    source_file_type: null,
    created_at: '2024-01-01T00:00:00Z',
    last_retrieval_timestamp: null,
    schedule: null,
    schedule_enabled: false,
    data_id: null,
    metadata_id: null,
    final_table_name: hasFinalTable ? `final_${id}` : null,
    has_final_table: hasFinalTable,
    access_level: accessLevel,
    public_access: 'unconfigured'
  })

  // Helper to flush pending requests
  const flushPendingRequests = () => {
    const pendingRequests = httpMock.match(() => true)
    pendingRequests.forEach((req) => {
      if (req.cancelled) return
      if (
        /\/(organizations|owners|access-levels|recurrences)$/.test(
          req.request.url
        )
      ) {
        req.flush([])
      } else {
        req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
      }
    })
  }

  beforeEach(async () => {
    matDialog = { open: vi.fn() }
    navService = {
      catalogueUrl: vi.fn().mockReturnValue(null),
      openCatalogue: vi.fn()
    }
    await TestBed.configureTestingModule({
      imports: [
        IntegrityLinkListComponent,
        TranslateTestingModule.withTranslations({
          en: {
            'integrityLinks.title': 'Integrity Links',
            'integrityLinks.loadMore': 'Load More',
            'integrityLinks.noItems': 'No items',
            'integrityLinks.emptyList': 'No dataset found',
            'integrityLinks.noResults': 'No results',
            'integrityLinks.view': 'View',
            'dashboard.deleteDataset': 'Delete dataset',
            'dashboard.deleteDatasetConfirm': 'Are you sure?',
            'common.cancel': 'Cancel',
            'common.delete': 'Delete'
          }
        })
          .withDefaultLanguage('en')
          .withCompiler(new TranslateMessageFormatCompiler())
      ],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        {
          provide: ApiConfiguration,
          useValue: { rootUrl: 'http://localhost:8000' }
        },
        {
          provide: MatDialog,
          useValue: matDialog
        },
        {
          provide: IntlinkNavService,
          useValue: navService
        }
      ]
    }).compileComponents()

    httpMock = TestBed.inject(HttpTestingController)
    router = TestBed.inject(Router)
  })

  afterEach(() => {
    flushPendingRequests()
    httpMock.verify()
  })

  describe('Initial Load', () => {
    it('should load integrity links on component init', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      expect(component.loading()).toBe(true)

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      expect(req.request.method).toBe('GET')

      req.flush({
        items: [createMockItem('1'), createMockItem('2')],
        has_more: true,
        offset: 0
      })

      // Wait for promise to resolve
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.integrityLinks().length).toBe(2)
      expect(component.integrityLinks()[0].id).toBe('1')
    })

    it('should set loading to false after load completes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      expect(component.loading()).toBe(true)

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.loading()).toBe(false)
    })

    it('should update hasMore from API response', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )

      req.flush({
        items: [createMockItem('1')],
        has_more: true,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.hasMore()).toBe(true)
    })

    it('should set hasMore to false when no more items', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )

      req.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.hasMore()).toBe(false)
    })
  })

  describe('Organization column', () => {
    it('should display the organization long name with a title tooltip, falling back to the short name', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [
          {
            ...createMockItem('1'),
            organization_display_name: 'Organisation Longue'
          },
          createMockItem('2')
        ],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))
      fixture.detectChanges()

      const cells = Array.from<HTMLElement>(
        fixture.nativeElement.querySelectorAll(
          '[data-test="integrity-link-row"] > div:nth-child(3)'
        )
      )

      expect(cells.map((el) => el.textContent?.trim())).toEqual([
        'Organisation Longue',
        'org'
      ])
      expect(cells.map((el) => el.title)).toEqual([
        'Organisation Longue',
        'org'
      ])
    })
  })

  describe('Reference column', () => {
    it('should show the reference icon only for reference datasets', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({
          items: [
            { ...createMockItem('1'), is_reference_dataset: true },
            createMockItem('2')
          ],
          has_more: false,
          offset: 0
        })

      await new Promise((resolve) => setTimeout(resolve, 10))
      fixture.detectChanges()

      const rows = Array.from<HTMLElement>(
        fixture.nativeElement.querySelectorAll(
          '[data-test="integrity-link-row"]'
        )
      )
      expect(
        rows.map(
          (row) => !!row.querySelector('ng-icon[name="iconoirBadgeCheck"]')
        )
      ).toEqual([true, false])
    })
  })

  describe('Status column', () => {
    it('should show the error icon only for datasets whose last run failed', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({
          items: [
            { ...createMockItem('1'), last_run_status: 'failed' },
            { ...createMockItem('2'), last_run_status: 'success' },
            createMockItem('3')
          ],
          has_more: false,
          offset: 0
        })

      await new Promise((resolve) => setTimeout(resolve, 10))
      fixture.detectChanges()

      const rows = Array.from<HTMLElement>(
        fixture.nativeElement.querySelectorAll(
          '[data-test="integrity-link-row"]'
        )
      )
      expect(
        rows.map(
          (row) => !!row.querySelector('ng-icon[name="matHighlightOffOutline"]')
        )
      ).toEqual([true, false, false])
    })
  })

  describe('Load More Pagination', () => {
    it('should take total from the first page and keep it when loading more', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      expect(component.total()).toBeNull()

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({
          items: [createMockItem('1')],
          has_more: true,
          offset: 0,
          next_offset: 1,
          total: 1005
        })
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.total()).toBe(1005)

      component.loadMore()
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=1&sort_by=created_at&sort_order=desc'
        )
        .flush({
          items: [createMockItem('2')],
          has_more: false,
          offset: 1,
          next_offset: 2,
          total: null
        })
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.total()).toBe(1005)
    })

    it('should append items when loadMore() is called', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1'), createMockItem('2')],
        has_more: true,
        offset: 0,
        next_offset: 2
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.integrityLinks().length).toBe(2)

      // Call loadMore
      component.loadMore()

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=2&sort_by=created_at&sort_order=desc'
      )
      loadMoreReq.flush({
        items: [createMockItem('3'), createMockItem('4')],
        has_more: false,
        offset: 2,
        next_offset: 4
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Items should be appended, not replaced
      expect(component.integrityLinks().length).toBe(4)
      expect(component.integrityLinks()[0].id).toBe('1')
      expect(component.integrityLinks()[2].id).toBe('3')
    })

    it('should pass correct offset parameter to API', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load with 3 items
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1'), createMockItem('2'), createMockItem('3')],
        has_more: true,
        offset: 0,
        next_offset: 3
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Call loadMore - offset should be next_offset from previous response
      component.loadMore()

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=3&sort_by=created_at&sort_order=desc'
      )
      expect(loadMoreReq.request.params.get('offset')).toBe('3')

      loadMoreReq.flush({
        items: [createMockItem('4')],
        has_more: false,
        offset: 3,
        next_offset: 4
      })
    })

    it('should set loadingMore to true during load, false after', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: true,
        offset: 0,
        next_offset: 1
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.loadingMore()).toBe(false)

      // Call loadMore
      component.loadMore()

      // loadingMore should be true immediately
      expect(component.loadingMore()).toBe(true)

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=1&sort_by=created_at&sort_order=desc'
      )
      loadMoreReq.flush({
        items: [createMockItem('2')],
        has_more: false,
        offset: 1,
        next_offset: 2
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.loadingMore()).toBe(false)
    })
  })

  describe('Navigation', () => {
    it('should navigate to /edit/:id when onRowClick is called with writable link', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const navigateSpy = vi.spyOn(router, 'navigate')

      // Complete initial load
      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [createMockItem('test-id-123', 'OWNER')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.onRowClick(createMockItem('test-id-123', 'OWNER'))

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'test-id-123', 'edit'])
    })

    it('should identify read-only links correctly', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      flushPendingRequests()

      expect(component.isReadOnly(createMockItem('1', 'READ'))).toBe(true)
      expect(component.isReadOnly(createMockItem('2', 'WRITE'))).toBe(false)
      expect(component.isReadOnly(createMockItem('3', 'OWNER'))).toBe(false)
      expect(component.isReadOnly(createMockItem('4', 'ADMIN'))).toBe(false)
      expect(component.isReadOnly(createMockItem('5', null))).toBe(false)
    })

    it('should not navigate when onRowClick is called with READ-only link', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const navigateSpy = vi.spyOn(router, 'navigate')

      flushPendingRequests()

      component.onRowClick(createMockItem('read-id', 'READ'))

      expect(navigateSpy).not.toHaveBeenCalled()
    })

    it('should navigate to /:id/edit when link has has_final_table=true', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const navigateSpy = vi.spyOn(router, 'navigate')

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [createMockItem('link-42')],
        has_more: false,
        offset: 0
      })
      await new Promise((resolve) => setTimeout(resolve, 10))

      component.onRowClick(createMockItem('link-42', 'OWNER', true))

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'link-42', 'edit'])
    })

    it('should navigate to /import/:id with step=2 when link has no final table', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const navigateSpy = vi.spyOn(router, 'navigate')

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [createMockItem('link-42')],
        has_more: false,
        offset: 0
      })
      await new Promise((resolve) => setTimeout(resolve, 10))

      component.onRowClick(createMockItem('link-42', 'OWNER', false))

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'import', 'link-42'], {
        queryParams: { step: 2 }
      })
    })

    it('should navigate to /:id/edit for direct access link without final table', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const navigateSpy = vi.spyOn(router, 'navigate')
      flushPendingRequests()

      component.onRowClick(
        createMockItem('link-da', 'OWNER', false, 'direct_access')
      )

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'link-da', 'edit'])
    })

    it('should navigate to /:id/edit for empty-type link even without final table', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const navigateSpy = vi.spyOn(router, 'navigate')

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({
        items: [createMockItem('link-empty', 'OWNER', false, 'empty')],
        has_more: false,
        offset: 0
      })
      await new Promise((resolve) => setTimeout(resolve, 10))

      component.onRowClick(
        createMockItem('link-empty', 'OWNER', false, 'empty')
      )

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'link-empty', 'edit'])
    })

    it('should open the catalogue when onViewClick is called', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      flushPendingRequests()

      const event = new MouseEvent('click')
      vi.spyOn(event, 'stopPropagation')

      const item = { ...createMockItem('1', 'OWNER'), metadata_id: 'meta-abc' }
      component.onViewClick(event, item)

      expect(event.stopPropagation).toHaveBeenCalled()
      expect(navService.openCatalogue).toHaveBeenCalledWith('meta-abc')
    })

    it('should not navigate on Enter presses bubbling from action buttons', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      flushPendingRequests()

      const navigateSpy = vi.spyOn(router, 'navigate')
      const row = document.createElement('div')
      const button = document.createElement('button')
      row.appendChild(button)
      const event = new KeyboardEvent('keydown', { key: 'Enter' })
      Object.defineProperty(event, 'currentTarget', { value: row })
      Object.defineProperty(event, 'target', { value: button })

      component.onRowKeydown(event, createMockItem('test-id-123', 'OWNER'))

      expect(navigateSpy).not.toHaveBeenCalled()
    })

    it('should navigate on Enter pressed on the row itself', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      flushPendingRequests()

      const navigateSpy = vi.spyOn(router, 'navigate')
      const row = document.createElement('div')
      const event = new KeyboardEvent('keydown', { key: 'Enter' })
      Object.defineProperty(event, 'currentTarget', { value: row })
      Object.defineProperty(event, 'target', { value: row })

      component.onRowKeydown(event, createMockItem('test-id-123', 'OWNER'))

      expect(navigateSpy).toHaveBeenCalledWith(['/', 'test-id-123', 'edit'])
    })

    it('should stop propagation so deleting does not trigger row navigation', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      flushPendingRequests()

      matDialog.open.mockReturnValue({ afterClosed: () => of(false) })
      const navigateSpy = vi.spyOn(router, 'navigate')
      const event = new MouseEvent('click')
      vi.spyOn(event, 'stopPropagation')

      component.deleteIntegrityLink(event, 'test-id-123')

      expect(event.stopPropagation).toHaveBeenCalled()
      expect(navigateSpy).not.toHaveBeenCalled()
    })
  })

  describe('Search', () => {
    it('should trigger debounced API call with search param', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Trigger search
      component.searchQuery.set('test')
      fixture.detectChanges()

      // Wait for debounce (300ms)
      await new Promise((resolve) => setTimeout(resolve, 350))

      const searchReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&search=test&sort_by=created_at&sort_order=desc'
      )
      expect(searchReq.request.method).toBe('GET')
      expect(searchReq.request.params.get('search')).toBe('test')

      searchReq.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })
    })

    it('should reset search and reload when clearSearch is called', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Set a search first
      component.searchQuery.set('test')
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const searchReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&search=test&sort_by=created_at&sort_order=desc'
      )
      searchReq.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Clear search
      component.searchQuery.set('')
      fixture.detectChanges()

      expect(component.searchQuery()).toBe('')

      await new Promise((resolve) => setTimeout(resolve, 350))

      const clearReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      expect(clearReq.request.params.has('search')).toBe(false)

      clearReq.flush({
        items: [createMockItem('1'), createMockItem('2')],
        has_more: false,
        offset: 0
      })
    })

    it('should include search param when loading more', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: true,
        offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Set search
      component.searchQuery.set('test')
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const searchReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&search=test&sort_by=created_at&sort_order=desc'
      )
      searchReq.flush({
        items: [createMockItem('a')],
        has_more: true,
        offset: 0,
        next_offset: 1
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Load more with search active
      component.loadMore()

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=1&search=test&sort_by=created_at&sort_order=desc'
      )
      expect(loadMoreReq.request.params.get('offset')).toBe('1')
      expect(loadMoreReq.request.params.get('search')).toBe('test')

      loadMoreReq.flush({
        items: [createMockItem('b')],
        has_more: false,
        offset: 1,
        next_offset: 2
      })
    })

    it('should not include search param when search is empty', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      expect(req.request.params.has('search')).toBe(false)

      req.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0
      })
    })
  })

  describe('Error Handling', () => {
    it('should set loading flags to false even on API error', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      expect(component.loading()).toBe(true)

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )

      // Simulate a network error
      req.error(new ProgressEvent('Network error'), {
        status: 500,
        statusText: 'Server Error'
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Loading should be false even after error
      expect(component.loading()).toBe(false)
    })

    it('should set loadingMore to false on error during pagination', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: true,
        offset: 0,
        next_offset: 1
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Call loadMore
      component.loadMore()

      expect(component.loadingMore()).toBe(true)

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=1&sort_by=created_at&sort_order=desc'
      )

      // Simulate error
      loadMoreReq.error(new ProgressEvent('Network error'), {
        status: 500,
        statusText: 'Server Error'
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.loadingMore()).toBe(false)
    })

    it('should preserve existing items on loadMore error', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      // Initial load
      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1'), createMockItem('2')],
        has_more: true,
        offset: 0,
        next_offset: 2
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.integrityLinks().length).toBe(2)

      // Call loadMore
      component.loadMore()

      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=2&sort_by=created_at&sort_order=desc'
      )

      // Simulate error
      loadMoreReq.error(new ProgressEvent('Network error'), {
        status: 500,
        statusText: 'Server Error'
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      // Existing items should be preserved
      expect(component.integrityLinks().length).toBe(2)
      expect(component.integrityLinks()[0].id).toBe('1')
    })
  })

  describe('Delete Dataset', () => {
    const setupWithItems = async (items: IntegrityLinkListItem[]) => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const req = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      req.flush({ items, has_more: false, offset: 0, total: items.length })

      await new Promise((resolve) => setTimeout(resolve, 10))
      return { fixture, component }
    }

    it('should call DELETE API on deleteIntegrityLink when confirmed', async () => {
      const { component } = await setupWithItems([
        createMockItem('1'),
        createMockItem('2')
      ])

      matDialog.open.mockReturnValue({ afterClosed: () => of(true) })

      const event = new MouseEvent('click')

      const deletePromise = component.deleteIntegrityLink(event, '1')

      await Promise.resolve()

      const deleteReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-link/1'
      )
      expect(deleteReq.request.method).toBe('DELETE')
      deleteReq.flush(null, { status: 204, statusText: 'No Content' })

      await deletePromise
    })

    it('should remove item from list on successful delete (204)', async () => {
      const { component } = await setupWithItems([
        createMockItem('1'),
        createMockItem('2')
      ])

      expect(component.integrityLinks().length).toBe(2)

      matDialog.open.mockReturnValue({ afterClosed: () => of(true) })

      const deletePromise = component.deleteIntegrityLink(
        new MouseEvent('click'),
        '1'
      )
      await Promise.resolve()

      const deleteReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-link/1'
      )
      deleteReq.flush(null, { status: 204, statusText: 'No Content' })

      await deletePromise

      expect(component.integrityLinks().length).toBe(1)
      expect(component.integrityLinks()[0].id).toBe('2')
      expect(component.total()).toBe(1)
    })

    it('should reload filter choices and drop selections no longer available after delete', async () => {
      const { component } = await setupWithItems([createMockItem('1')])
      const choicesUrl = (name: string) =>
        `http://localhost:8000/ingestion/integrity-links/${name}`
      const flushChoices = (recurrences: string[]) => {
        httpMock.expectOne(choicesUrl('organizations')).flush([])
        httpMock.expectOne(choicesUrl('owners')).flush([])
        httpMock.expectOne(choicesUrl('access-levels')).flush([])
        httpMock.expectOne(choicesUrl('recurrences')).flush(recurrences)
      }
      flushChoices(['EVERY_YEAR', 'NONE'])
      await new Promise((resolve) => setTimeout(resolve, 10))
      component.selectedRecurrence.set(['EVERY_YEAR', 'NONE'])

      matDialog.open.mockReturnValue({ afterClosed: () => of(true) })
      const deletePromise = component.deleteIntegrityLink(
        new MouseEvent('click'),
        '1'
      )
      await Promise.resolve()
      httpMock
        .expectOne('http://localhost:8000/ingestion/integrity-link/1')
        .flush(null, { status: 204, statusText: 'No Content' })
      await deletePromise

      flushChoices(['NONE'])
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.recurrenceChoices().map((c) => c.value)).toEqual([
        'NONE'
      ])
      expect(component.selectedRecurrence()).toEqual(['NONE'])
    })

    it('should NOT remove item from list on API failure', async () => {
      const { component } = await setupWithItems([
        createMockItem('1'),
        createMockItem('2')
      ])

      expect(component.integrityLinks().length).toBe(2)

      matDialog.open.mockReturnValue({ afterClosed: () => of(true) })

      const deletePromise = component.deleteIntegrityLink(
        new MouseEvent('click'),
        '1'
      )
      await Promise.resolve()

      const deleteReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-link/1'
      )
      deleteReq.error(new ProgressEvent('Network error'), {
        status: 500,
        statusText: 'Server Error'
      })

      await deletePromise

      expect(component.integrityLinks().length).toBe(2)
    })

    it('should NOT call API when user cancels confirm dialog', async () => {
      const { component } = await setupWithItems([createMockItem('1')])

      matDialog.open.mockReturnValue({ afterClosed: () => of(false) })

      await component.deleteIntegrityLink(new MouseEvent('click'), '1')

      httpMock.expectNone('http://localhost:8000/ingestion/integrity-link/1')

      expect(component.integrityLinks().length).toBe(1)
    })

    it('should reset deleting signal after completion', async () => {
      const { component } = await setupWithItems([createMockItem('1')])

      matDialog.open.mockReturnValue({ afterClosed: () => of(true) })

      const deletePromise = component.deleteIntegrityLink(
        new MouseEvent('click'),
        '1'
      )
      await Promise.resolve()

      const deleteReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-link/1'
      )
      deleteReq.flush(null, { status: 204, statusText: 'No Content' })

      await deletePromise

      expect(component.deleting()).toBeNull()
    })
  })

  describe('access and recurrence filters', () => {
    it('should populate access and recurrence choices from the backend', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/access-levels'
        )
        .flush(['open'])
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/recurrences'
        )
        .flush(['EVERY_DAY', 'NONE'])
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/organizations'
        )
        .flush([])
      httpMock
        .expectOne('http://localhost:8000/ingestion/integrity-links/owners')
        .flush([])

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.accessChoices().map((c) => c.value)).toEqual(['open'])
      expect(component.recurrenceChoices()).toEqual([
        { value: 'EVERY_DAY', label: 'recurrence.preset.EVERY_DAY' },
        { value: 'NONE', label: 'recurrence.none' }
      ])
    })

    it('should ignore filter choices from a superseded load', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      const choicesUrl = (name: string) =>
        `http://localhost:8000/ingestion/integrity-links/${name}`
      const loadChoices = () =>
        (
          component as unknown as { loadFilterChoices(): Promise<void> }
        ).loadFilterChoices()

      loadChoices()
      await Promise.resolve()
      const [stale, fresh] = httpMock.match(choicesUrl('recurrences'))
      for (const name of ['organizations', 'owners', 'access-levels']) {
        httpMock.match(choicesUrl(name)).forEach((req) => req.flush([]))
      }
      fresh.flush(['NONE'])
      await new Promise((resolve) => setTimeout(resolve, 10))
      stale.flush(['EVERY_DAY'])
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.recurrenceChoices().map((c) => c.value)).toEqual([
        'NONE'
      ])
    })

    it('should trigger a reload with the access param when selectedAccess changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedAccess.set(['open'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('access')?.join(',') === 'open'
      )
      expect(req.request.method).toBe('GET')
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
    })

    it('should trigger a reload with the recurrence param when selectedRecurrence changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedRecurrence.set(['EVERY_DAY'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('recurrence')?.join(',') === 'EVERY_DAY'
      )
      expect(req.request.method).toBe('GET')
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
    })

    it('should trigger a reload with the boolean reference param when selectedReference changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({ items: [], has_more: false, offset: 0, next_offset: 0 })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedReference.set(['true'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('reference')?.join(',') === 'true'
      )
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
      expect(component.hasActiveFilters()).toBe(true)
    })

    it('should offer every status', () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      expect(component.statusChoices()).toEqual([
        { value: 'failed', label: 'integrityLinks.filters.status.failed' },
        { value: 'success', label: 'integrityLinks.filters.status.success' }
      ])
    })

    it('should trigger a reload with the last_run_status param when selectedStatus changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({ items: [], has_more: false, offset: 0, next_offset: 0 })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedStatus.set(['failed'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('last_run_status')?.join(',') === 'failed'
      )
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
      expect(component.hasActiveFilters()).toBe(true)
    })

    it('should show noResults, not emptyList, when only a filter is active and there are zero results', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedAccess.set(['open'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) => r.url === 'http://localhost:8000/ingestion/integrity-links/'
      )
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
      await new Promise((resolve) => setTimeout(resolve, 10))
      fixture.detectChanges()

      expect(component.hasActiveFilters()).toBe(true)

      const compiled = fixture.nativeElement as HTMLElement
      expect(compiled.textContent).toContain('No results')
      expect(compiled.textContent).not.toContain('No dataset found')
    })

    it('should not reload when a filter change is reverted within the debounce window', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedAccess.set(['open'])
      fixture.detectChanges()
      component.selectedAccess.set([])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      httpMock.expectNone(
        (r) => r.url === 'http://localhost:8000/ingestion/integrity-links/'
      )
      expect(component.loading()).toBe(false)
      expect(component.integrityLinks()).toHaveLength(1)
    })

    it('should discard a load-more response that arrives after a filter reload', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [createMockItem('1')],
        has_more: true,
        offset: 0,
        next_offset: 1
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.loadMore()
      const loadMoreReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=1&sort_by=created_at&sort_order=desc'
      )

      component.selectedAccess.set(['open'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const reloadReq = httpMock.expectOne(
        (r) => r.params.getAll('access')?.join(',') === 'open'
      )
      reloadReq.flush({
        items: [createMockItem('2')],
        has_more: false,
        offset: 0,
        next_offset: 1
      })
      await new Promise((resolve) => setTimeout(resolve, 10))

      loadMoreReq.flush({
        items: [createMockItem('3')],
        has_more: true,
        offset: 1,
        next_offset: 2
      })
      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.integrityLinks().map((l) => l.id)).toEqual(['2'])
      expect(component.hasMore()).toBe(false)
      expect(component.loadingMore()).toBe(false)
    })
  })

  describe('organization and owner filters', () => {
    it('should populate organizationChoices and ownerChoices from the backend', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({ items: [], has_more: false, offset: 0, next_offset: 0 })

      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/organizations'
        )
        .flush([{ id: 'c2c', label: 'Camptocamp' }])

      httpMock
        .expectOne('http://localhost:8000/ingestion/integrity-links/owners')
        .flush([
          { id: 'jdoe', label: 'John Doe' },
          { id: 'asmith', label: 'Alice Smith' }
        ])
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/access-levels'
        )
        .flush([])
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/recurrences'
        )
        .flush([])

      await new Promise((resolve) => setTimeout(resolve, 10))

      expect(component.organizationChoices()).toEqual([
        { value: 'c2c', label: 'Camptocamp' }
      ])
      expect(component.ownerChoices()).toEqual([
        { value: 'jdoe', label: 'John Doe' },
        { value: 'asmith', label: 'Alice Smith' }
      ])
    })

    it('should trigger a reload with the organization param when selectedOrganization changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedOrganization.set(['c2c'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('organization')?.join(',') === 'c2c'
      )
      expect(req.request.method).toBe('GET')
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
    })

    it('should trigger a reload with the owner param when selectedOwner changes', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance

      const initialReq = httpMock.expectOne(
        'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
      )
      initialReq.flush({
        items: [],
        has_more: false,
        offset: 0,
        next_offset: 0
      })

      await new Promise((resolve) => setTimeout(resolve, 10))

      component.selectedOwner.set(['jdoe'])
      fixture.detectChanges()
      await new Promise((resolve) => setTimeout(resolve, 350))

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
          r.params.getAll('owner')?.join(',') === 'jdoe'
      )
      expect(req.request.method).toBe('GET')
      req.flush({ items: [], has_more: false, offset: 0, next_offset: 0 })
    })
  })

  describe('Sorting', () => {
    const flushInitialLoad = async () => {
      httpMock
        .expectOne(
          'http://localhost:8000/ingestion/integrity-links/?offset=0&sort_by=created_at&sort_order=desc'
        )
        .flush({
          items: [createMockItem('1')],
          has_more: false,
          offset: 0,
          next_offset: 1
        })
      await new Promise((resolve) => setTimeout(resolve, 10))
    }

    const expectReload = async (
      sortBy: string | null,
      sortOrder: string | null
    ) => {
      await new Promise((resolve) => setTimeout(resolve, 350))
      httpMock
        .expectOne(
          (r) =>
            r.url === 'http://localhost:8000/ingestion/integrity-links/' &&
            r.params.get('offset') === '0' &&
            r.params.get('sort_by') === sortBy &&
            r.params.get('sort_order') === sortOrder
        )
        .flush({
          items: [createMockItem('1')],
          has_more: false,
          offset: 0,
          next_offset: 1
        })
    }

    const clickHeader = async (
      fixture: ComponentFixture<IntegrityLinkListComponent>,
      dataTest: string
    ) => {
      await new Promise((resolve) => setTimeout(resolve, 10))
      fixture.detectChanges()
      fixture.nativeElement.querySelector(`[data-test="${dataTest}"]`).click()
      fixture.detectChanges()
    }

    const headerIcon = (
      fixture: ComponentFixture<IntegrityLinkListComponent>,
      dataTest: string
    ): Element | null =>
      fixture.nativeElement.querySelector(
        `[data-test="${dataTest}"] [data-test="sort-icon"]`
      )

    it('should sort on creation date, newest first, by default and show its arrow', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()
      fixture.detectChanges()

      expect(headerIcon(fixture, 'sort-created-at')).not.toBeNull()
      expect(component.sortIcon('created_at')).toBe('matExpandMore')
      expect(component.ariaSort('created_at')).toBe('descending')
      expect(headerIcon(fixture, 'sort-title')).toBeNull()
      expect(component.ariaSort('title')).toBe('none')
    })

    it('should hint the first click direction on unsorted columns only', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      await flushInitialLoad()
      fixture.detectChanges()

      const hint = (dataTest: string): Element | null =>
        fixture.nativeElement.querySelector(
          `[data-test="${dataTest}"] [data-test="sort-icon-hint"]`
        )
      expect(fixture.componentInstance.firstSortIcon('title')).toBe(
        'matExpandLess'
      )
      expect(fixture.componentInstance.firstSortIcon('created_at')).toBe(
        'matExpandMore'
      )
      expect(hint('sort-title')).not.toBeNull()
      expect(hint('sort-created-at')).toBeNull()

      await clickHeader(fixture, 'sort-title')
      await expectReload('title', 'asc')
      fixture.detectChanges()
      expect(hint('sort-title')).toBeNull()
      expect(headerIcon(fixture, 'sort-title')).not.toBeNull()
      expect(hint('sort-created-at')).not.toBeNull()
    })

    it('should toggle title between A to Z and Z to A, never leaving it unsorted', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()
      fixture.detectChanges()

      await clickHeader(fixture, 'sort-title')
      await expectReload('title', 'asc')
      expect(component.sortIcon('title')).toBe('matExpandLess')
      expect(component.ariaSort('title')).toBe('ascending')

      await clickHeader(fixture, 'sort-title')
      await expectReload('title', 'desc')
      expect(component.sortIcon('title')).toBe('matExpandMore')

      await clickHeader(fixture, 'sort-title')
      await expectReload('title', 'asc')
      expect(component.sortIcon('title')).toBe('matExpandLess')
    })

    it('should toggle the default creation date sort to oldest first, then back to newest first', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()
      fixture.detectChanges()

      await clickHeader(fixture, 'sort-created-at')
      await expectReload('created_at', 'asc')
      expect(component.sortIcon('created_at')).toBe('matExpandLess')

      await clickHeader(fixture, 'sort-created-at')
      await expectReload('created_at', 'desc')
      expect(component.sortIcon('created_at')).toBe('matExpandMore')
    })

    it('should replace the active sort when the other column header is clicked', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()
      fixture.detectChanges()

      await clickHeader(fixture, 'sort-title')
      await expectReload('title', 'asc')
      await clickHeader(fixture, 'sort-created-at')
      await expectReload('created_at', 'desc')

      expect(component.sortIcon('title')).toBeNull()
      expect(component.sortIcon('created_at')).toBe('matExpandMore')
    })

    it('should keep the header visible while the sorted list is loading', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()
      fixture.detectChanges()

      await clickHeader(fixture, 'sort-title')
      await new Promise((resolve) => setTimeout(resolve, 350))
      fixture.detectChanges()
      expect(component.loading()).toBe(true)
      expect(
        fixture.nativeElement.querySelector('[data-test="sort-title"]')
      ).not.toBeNull()
      expect(headerIcon(fixture, 'sort-title')).not.toBeNull()

      await expectReload('title', 'asc')
    })

    it('should not count sorting as an active filter', async () => {
      const fixture = TestBed.createComponent(IntegrityLinkListComponent)
      const component = fixture.componentInstance
      await flushInitialLoad()

      component.sortOn('title')
      fixture.detectChanges()
      await expectReload('title', 'asc')
      expect(component.hasActiveFilters()).toBe(false)
    })
  })
})
