import { ComponentFixture, TestBed } from '@angular/core/testing'
import { Component, Input } from '@angular/core'
import { MatDialog } from '@angular/material/dialog'
import { TranslateModule } from '@ngx-translate/core'
import { NgIconComponent } from '@ng-icons/core'
import { EditorFacade } from 'geonetwork-ui'
import { BehaviorSubject, of } from 'rxjs'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Api } from '../../core/api/api'
import { IntegrityLinkStore } from '../../core/stores/integrity-link.store'
import { OperationToastStore } from '../../core/stores/operation-toast.store'
import { AiGenerateButtonComponent } from './ai-generate-button.component'

@Component({ selector: 'ng-icon', standalone: true, template: '' })
class MockNgIconComponent {
  @Input() name: any
  @Input() size: any
}

describe('AiGenerateButtonComponent', () => {
  let component: AiGenerateButtonComponent
  let fixture: ComponentFixture<AiGenerateButtonComponent>

  let mockApi: { invoke: ReturnType<typeof vi.fn> }
  let mockEditorFacade: any
  let mockStore: any
  let mockMatDialog: { open: ReturnType<typeof vi.fn> }
  let mockToastStore: {
    addAISuccess: ReturnType<typeof vi.fn>
    addError: ReturnType<typeof vi.fn>
  }

  let recordSubject: BehaviorSubject<any>

  beforeEach(async () => {
    recordSubject = new BehaviorSubject<any>(null)

    mockEditorFacade = {
      record$: recordSubject.asObservable(),
      changedSinceSave$: of(false),
      updateRecordField: vi.fn()
    }

    mockStore = {
      intlinkId: vi.fn().mockReturnValue('test-intlink-id')
    }

    mockApi = {
      invoke: vi.fn().mockResolvedValue({
        title: 'Generated Title',
        abstract: 'Generated abstract.',
        keywords: ['kw1', 'kw2'],
        topic_categories: ['transportation']
      })
    }

    mockMatDialog = {
      open: vi.fn().mockReturnValue({ afterClosed: () => of(true) })
    }

    mockToastStore = {
      addAISuccess: vi.fn(),
      addError: vi.fn()
    }

    await TestBed.configureTestingModule({
      imports: [AiGenerateButtonComponent, TranslateModule.forRoot()],
      providers: [
        { provide: Api, useValue: mockApi },
        { provide: EditorFacade, useValue: mockEditorFacade },
        { provide: IntegrityLinkStore, useValue: mockStore },
        { provide: MatDialog, useValue: mockMatDialog },
        { provide: OperationToastStore, useValue: mockToastStore }
      ]
    })
      .overrideComponent(AiGenerateButtonComponent, {
        remove: { imports: [NgIconComponent] },
        add: { imports: [MockNgIconComponent] }
      })
      .compileComponents()

    fixture = TestBed.createComponent(AiGenerateButtonComponent)
    component = fixture.componentInstance
    fixture.detectChanges()
  })

  it('should create', () => {
    expect(component).toBeTruthy()
  })

  describe('initial state', () => {
    it('should start with dropdown closed', () => {
      expect(component.aiDropdownOpen()).toBe(false)
    })

    it('should not be generating', () => {
      expect(component.isGeneratingAI()).toBe(false)
    })
  })

  describe('toggleAiDropdown()', () => {
    it('should open the dropdown', () => {
      component.toggleAiDropdown()
      expect(component.aiDropdownOpen()).toBe(true)
    })

    it('should close the dropdown when called again', () => {
      component.toggleAiDropdown()
      component.toggleAiDropdown()
      expect(component.aiDropdownOpen()).toBe(false)
    })
  })

  describe('onGenerateWithAI()', () => {
    const mockRecord = {
      title: 'My Title',
      abstract: 'My abstract',
      keywords: [{ label: 'kw1', type: 'theme' }],
      topics: ['transportation']
    }

    beforeEach(() => {
      recordSubject.next(mockRecord)
    })

    it('should close the dropdown', async () => {
      component.aiDropdownOpen.set(true)
      await component.onGenerateWithAI()
      expect(component.aiDropdownOpen()).toBe(false)
    })

    it('should call the API without field statistics by default', async () => {
      await component.onGenerateWithAI()
      expect(mockApi.invoke).toHaveBeenCalledOnce()
      expect(mockApi.invoke.mock.calls[0][1].body.field_stats).toBe(false)
    })

    it('should send the custom prompt as extra context', async () => {
      component.aiCustomPrompt.set('  Focus on bikes  ')
      await component.onSendCustomPrompt()
      expect(mockApi.invoke.mock.calls[0][1].body.extra_context).toBe(
        'Focus on bikes'
      )
      expect(component.aiCustomPrompt()).toBe('')
    })

    it('should ask for the field statistics when checked', async () => {
      component.aiFieldStats.set(true)
      await component.onGenerateWithAI()
      expect(mockApi.invoke.mock.calls[0][1].body.field_stats).toBe(true)
    })

    it('should update the fields in the editor', async () => {
      await component.onGenerateWithAI()
      expect(mockEditorFacade.updateRecordField).toHaveBeenCalledWith(
        'title',
        'Generated Title'
      )
      expect(mockEditorFacade.updateRecordField).toHaveBeenCalledWith(
        'abstract',
        'Generated abstract.'
      )
      expect(mockEditorFacade.updateRecordField).toHaveBeenCalledWith(
        'topics',
        ['transportation']
      )
    })

    it('should fill the feature catalogue with the generated attributes', async () => {
      mockStore.integrityLink = vi
        .fn()
        .mockReturnValue({ layer_qualified_name: 'org:communes' })
      mockApi.invoke.mockResolvedValue({
        title: 'Generated Title',
        abstract: 'Generated abstract.',
        keywords: [],
        topic_categories: [],
        attribute_descriptions: [
          {
            name: 'type',
            type: 'string',
            description: 'Type de commune',
            values: ['village', 'ville']
          },
          { name: 'population', type: 'integer', description: '' }
        ]
      })
      await component.onGenerateWithAI()
      expect(mockEditorFacade.updateRecordField).toHaveBeenCalledWith(
        'featureTypeDescriptions',
        [
          {
            name: 'org:communes',
            attributes: [
              {
                name: 'type',
                type: 'string',
                description: 'Type de commune',
                values: [{ value: 'village' }, { value: 'ville' }]
              },
              {
                name: 'population',
                type: 'integer',
                description: undefined,
                values: undefined
              }
            ]
          }
        ]
      )
    })

    it('should show success toast after generation', async () => {
      await component.onGenerateWithAI()
      expect(mockToastStore.addAISuccess).toHaveBeenCalledWith(
        'info.operation.aiMetadataGeneration'
      )
    })

    it('should reset isGeneratingAI to false after success', async () => {
      await component.onGenerateWithAI()
      expect(component.isGeneratingAI()).toBe(false)
    })

    it('should show error toast and reset isGeneratingAI on API failure', async () => {
      mockApi.invoke.mockRejectedValueOnce(new Error('Network error'))
      await component.onGenerateWithAI()
      expect(mockToastStore.addError).toHaveBeenCalledWith(
        'aiMetadataGeneration'
      )
      expect(component.isGeneratingAI()).toBe(false)
    })

    it('should not fill another record opened during generation', async () => {
      mockApi.invoke.mockImplementationOnce(async () => {
        recordSubject.next({ ...mockRecord, uniqueIdentifier: 'other-record' })
        return {
          title: 'Generated Title',
          abstract: 'Generated abstract.',
          keywords: ['kw1'],
          topic_categories: []
        }
      })
      await component.onGenerateWithAI()
      expect(mockEditorFacade.updateRecordField).not.toHaveBeenCalled()
      expect(mockToastStore.addAISuccess).not.toHaveBeenCalled()
      expect(component.isGeneratingAI()).toBe(false)
    })

    it('should not fill the editor if the integrity link changed during generation', async () => {
      mockApi.invoke.mockImplementationOnce(async () => {
        mockStore.intlinkId.mockReturnValue('other-intlink-id')
        return {
          title: 'Generated Title',
          abstract: 'Generated abstract.',
          keywords: ['kw1'],
          topic_categories: []
        }
      })
      await component.onGenerateWithAI()
      expect(mockEditorFacade.updateRecordField).not.toHaveBeenCalled()
    })

    it('should not call the API if intlinkId is missing', async () => {
      mockStore.intlinkId.mockReturnValue(null)
      await component.onGenerateWithAI()
      expect(mockApi.invoke).not.toHaveBeenCalled()
    })

    describe('with unsaved changes', () => {
      beforeEach(() => {
        mockEditorFacade.changedSinceSave$ = of(true)
        // Recreate component with updated facade
        fixture = TestBed.createComponent(AiGenerateButtonComponent)
        component = fixture.componentInstance
        recordSubject.next(mockRecord)
        fixture.detectChanges()
      })

      it('should open confirmation dialog when there are unsaved changes', async () => {
        await component.onGenerateWithAI()
        expect(mockMatDialog.open).toHaveBeenCalled()
      })

      it('should not call API if user cancels the dialog', async () => {
        mockMatDialog.open.mockReturnValueOnce({ afterClosed: () => of(false) })
        await component.onGenerateWithAI()
        expect(mockApi.invoke).not.toHaveBeenCalled()
      })

      it('should call API if user confirms the dialog', async () => {
        mockMatDialog.open.mockReturnValueOnce({ afterClosed: () => of(true) })
        await component.onGenerateWithAI()
        expect(mockApi.invoke).toHaveBeenCalled()
      })
    })
  })
})
