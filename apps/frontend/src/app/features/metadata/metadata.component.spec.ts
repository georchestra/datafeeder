import { Component, EventEmitter, Input, Output, signal } from '@angular/core'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideHttpClient } from '@angular/common/http'
import { provideRouter } from '@angular/router'
import { NgIconComponent } from '@ng-icons/core'
import { TranslateModule } from '@ngx-translate/core'
import {
  ButtonComponent,
  DEFAULT_CONFIGURATION,
  EditorFacade,
  RecordFormComponent,
  RecordsRepositoryInterface
} from 'geonetwork-ui'
import { BehaviorSubject, firstValueFrom, of } from 'rxjs'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Api } from '../../core/api/api'
import { IntegrityLinkStore } from '../../core/stores/integrity-link.store'
import { MetadataComponent } from './metadata.component'

@Component({ selector: 'gn-ui-button', standalone: true, template: '' })
class MockButtonComponent {
  @Input() type: any
  @Input() extraClass: any
  @Output() buttonClick = new EventEmitter<void>()
}

@Component({ selector: 'gn-ui-record-form', standalone: true, template: '' })
class MockRecordFormComponent {}

@Component({ selector: 'ng-icon', standalone: true, template: '' })
class MockNgIconComponent {
  @Input() name: any
  @Input() size: any
}

describe('MetadataComponent', () => {
  let component: MetadataComponent
  let fixture: ComponentFixture<MetadataComponent>

  let mockEditorFacade: any
  let mockRepo: any
  let mockIntegrityLinkStore: any
  let mockApi: any

  let recordSubject: BehaviorSubject<any>
  let configSubject: BehaviorSubject<any>
  let currentPageSubject: BehaviorSubject<number>

  const integrityLinkSignal = signal<any>(null)
  const isEmptyDatasetSignal = signal(false)

  beforeEach(async () => {
    recordSubject = new BehaviorSubject(null)
    configSubject = new BehaviorSubject(
      JSON.parse(JSON.stringify(DEFAULT_CONFIGURATION))
    ) // Deep copy
    currentPageSubject = new BehaviorSubject(0)

    mockEditorFacade = {
      record$: recordSubject.asObservable(),
      editorConfig$: configSubject.asObservable(),
      currentPage$: currentPageSubject.asObservable(),
      changedSinceSave$: of(false),
      setConfiguration: vi.fn(),
      openRecord: vi.fn(),
      setCurrentPage: vi.fn()
    }

    mockRepo = {
      openRecordForEdition: vi
        .fn()
        .mockReturnValue(of([{ uuid: '123' }, { id: 'src' }]))
    }

    mockIntegrityLinkStore = {
      integrityLink: integrityLinkSignal,
      isEmptyDataset: isEmptyDatasetSignal
    }

    mockApi = {
      invoke: vi.fn().mockResolvedValue({ dag_runs: [] })
    }

    window.scroll = vi.fn()

    await TestBed.configureTestingModule({
      imports: [MetadataComponent, TranslateModule.forRoot()],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        { provide: EditorFacade, useValue: mockEditorFacade },
        { provide: RecordsRepositoryInterface, useValue: mockRepo },
        { provide: IntegrityLinkStore, useValue: mockIntegrityLinkStore },
        { provide: Api, useValue: mockApi }
      ]
    })
      .overrideComponent(MetadataComponent, {
        remove: {
          imports: [ButtonComponent, NgIconComponent, RecordFormComponent]
        },
        add: {
          imports: [
            MockButtonComponent,
            MockRecordFormComponent,
            MockNgIconComponent
          ]
        }
      })
      .compileComponents()

    fixture = TestBed.createComponent(MetadataComponent)
    component = fixture.componentInstance
    integrityLinkSignal.set(null)
    isEmptyDatasetSignal.set(false)
  })

  it('should create', () => {
    fixture.detectChanges()
    expect(component).toBeTruthy()
  })

  describe('Initialization & Configuration', () => {
    it('should keep the feature catalog and annexes sections in the resources page', () => {
      fixture.detectChanges()

      expect(mockEditorFacade.setConfiguration).toHaveBeenCalled()
      const callArgs = mockEditorFacade.setConfiguration.mock.calls[0][0]
      expect(
        callArgs.pages[1].sections.map((section: any) => section.labelKey)
      ).toEqual([
        'editor.record.form.section.featureCatalog.label',
        'editor.record.form.section.annexes.label'
      ])
    })

    it('should not mutate DEFAULT_CONFIGURATION across multiple inits', () => {
      const originalPages = DEFAULT_CONFIGURATION.pages
      const originalResourceSections = DEFAULT_CONFIGURATION.pages[1].sections
      const originalSectionsLength = originalResourceSections.length

      fixture.detectChanges()
      TestBed.createComponent(MetadataComponent).detectChanges()

      expect(DEFAULT_CONFIGURATION.pages).toBe(originalPages)
      expect(DEFAULT_CONFIGURATION.pages[1].sections).toBe(
        originalResourceSections
      )
      expect(DEFAULT_CONFIGURATION.pages[1].sections.length).toBe(
        originalSectionsLength
      )

      const secondCallConfig =
        mockEditorFacade.setConfiguration.mock.calls[1][0]
      expect(secondCallConfig.pages[1].sections.length).toBe(2)
    })

    const featureCatalogField = (config: any) =>
      config.pages[1].sections
        .flatMap((section: any) => section.fields)
        .find((field: any) => field.model === 'featureTypeDescriptions')

    it('should prefill the feature catalog with the layer name once the dataset is loaded', () => {
      fixture.detectChanges()
      expect(
        featureCatalogField(mockEditorFacade.setConfiguration.mock.lastCall[0])
          .formFieldConfig.defaultValue
      ).toBeUndefined()

      integrityLinkSignal.set({
        id: 'intlink-1',
        layer_qualified_name: 'org:roads'
      })
      fixture.detectChanges()

      expect(
        featureCatalogField(mockEditorFacade.setConfiguration.mock.lastCall[0])
          .formFieldConfig.defaultValue
      ).toEqual([{ name: 'org:roads', description: '', attributes: [] }])
    })

    const referenceField = (config: any) =>
      config.pages[0].sections
        .flatMap((section: any) => section.fields)
        .find(
          (field: any) => field.modelSpecifier === 'flags:IS_REFERENCE_DATASET'
        )

    it('should keep the reference dataset toggle for a dataset with data', () => {
      fixture.detectChanges()

      const config = mockEditorFacade.setConfiguration.mock.calls[0][0]
      expect(referenceField(config)).toBeDefined()
    })

    it('should remove the reference dataset toggle for a dataset without data', () => {
      isEmptyDatasetSignal.set(true)
      fixture.detectChanges()

      const config = mockEditorFacade.setConfiguration.mock.calls[0][0]
      expect(referenceField(config)).toBeUndefined()
      expect(config.pages[0].sections[0].fields.length).toBe(
        DEFAULT_CONFIGURATION.pages[0].sections[0].fields.length - 1
      )
    })
  })

  describe('Reactive Loading (Effect)', () => {
    it('should load metadata when processing status is success', async () => {
      const mockLink = { id: 'intlink-1', metadata_id: 'meta-123' }
      mockApi.invoke.mockResolvedValue({
        dag_runs: [{ dag_run_id: 'run-1', state: 'success' }]
      })

      integrityLinkSignal.set(mockLink)

      fixture.detectChanges()
      await fixture.whenStable()

      expect(mockRepo.openRecordForEdition).toHaveBeenCalledWith('meta-123')
      expect(mockEditorFacade.openRecord).toHaveBeenCalledWith(
        expect.objectContaining({ uuid: '123' }),
        expect.objectContaining({ id: 'src' })
      )
    })

    it.each([
      ['a successful run', [{ dag_run_id: 'run-1', state: 'success' }]],
      ['no runs', []]
    ])(
      'should retain the existing record and its edits when there is %s',
      async (_description, dagRuns) => {
        const editedRecord = {
          uniqueIdentifier: 'meta-123',
          title: 'Unsaved changes'
        }
        recordSubject.next(editedRecord)
        integrityLinkSignal.set({ id: 'intlink-1', metadata_id: 'meta-123' })
        mockApi.invoke.mockResolvedValue({ dag_runs: dagRuns })

        fixture.detectChanges()
        await fixture.whenStable()

        expect(component.isRecordLoaded()).toBe(true)
        expect(recordSubject.value).toBe(editedRecord)
        expect(mockRepo.openRecordForEdition).not.toHaveBeenCalled()
        expect(mockEditorFacade.openRecord).not.toHaveBeenCalled()
      }
    )

    it('should load metadata for a different record', async () => {
      recordSubject.next({ uniqueIdentifier: 'other-metadata' })
      integrityLinkSignal.set({ id: 'intlink-1', metadata_id: 'meta-123' })

      fixture.detectChanges()
      await fixture.whenStable()

      expect(mockRepo.openRecordForEdition).toHaveBeenCalledWith('meta-123')
      expect(mockEditorFacade.openRecord).toHaveBeenCalled()
    })

    it('should NOT load metadata if processing status is not success', async () => {
      const mockLink = { id: 'intlink-1', metadata_id: 'meta-123' }
      mockApi.invoke.mockResolvedValue({
        dag_runs: [{ dag_run_id: 'run-1', state: 'failed' }]
      })

      integrityLinkSignal.set(mockLink)

      fixture.detectChanges()
      await fixture.whenStable()

      expect(mockRepo.openRecordForEdition).not.toHaveBeenCalled()
    })

    it('should NOT load metadata if integrityLink is null', async () => {
      integrityLinkSignal.set(null)
      fixture.detectChanges()
      await fixture.whenStable()
      expect(mockRepo.openRecordForEdition).not.toHaveBeenCalled()
    })
  })

  describe('Navigation & UI Interaction', () => {
    beforeEach(() => {
      fixture.detectChanges()
    })

    it('should set current page when clicking a section', () => {
      const pageIndex = 2
      component.pageSectionClickHandler(pageIndex)
      expect(mockEditorFacade.setCurrentPage).toHaveBeenCalledWith(pageIndex)
    })

    it('isCurrentPage should return true for matching index', async () => {
      currentPageSubject.next(1)

      const isCurrent = await firstValueFrom(component.isCurrentPage(1))
      const isNotCurrent = await firstValueFrom(component.isCurrentPage(0))

      expect(isCurrent).toBe(true)
      expect(isNotCurrent).toBe(false)
    })

    it('should change page when pageSectionClickHandler is called', () => {
      component.pageSectionClickHandler(2)
      expect(mockEditorFacade.setCurrentPage).toHaveBeenCalledWith(2)
    })

    it('should go to previous page and scroll top', async () => {
      currentPageSubject.next(2)
      await component.previousPageButtonHandler()
      expect(mockEditorFacade.setCurrentPage).toHaveBeenCalledWith(1)
      expect(window.scroll).toHaveBeenCalledWith({ top: 0 })
    })

    it('should go to next page and scroll top', async () => {
      currentPageSubject.next(1)
      await component.nextPageButtonHandler()
      expect(mockEditorFacade.setCurrentPage).toHaveBeenCalledWith(2)
      expect(window.scroll).toHaveBeenCalledWith({ top: 0 })
    })
  })

  describe('View Logic (Signals & Observables)', () => {
    it('isRecordLoaded should follow the editor record status', () => {
      fixture.detectChanges()
      expect(component.isRecordLoaded()).toBe(false)

      integrityLinkSignal.set({ id: 'intlink-1', metadata_id: 'loaded' })
      recordSubject.next({ uniqueIdentifier: 'other' })
      expect(component.isRecordLoaded()).toBe(false)

      recordSubject.next({ uniqueIdentifier: 'loaded' })
      fixture.detectChanges()
      expect(component.isRecordLoaded()).toBe(true)
    })

    it('isLastPage$ should be true when on the last index', async () => {
      const config = { pages: [{}, {}] } // 2 pages
      configSubject.next(config)

      currentPageSubject.next(1) // Index 1 = Page 2
      const isLast = await firstValueFrom(component.isLastPage$)
      expect(isLast).toBe(true)
    })
  })
})
