import { Component, computed, input, inject, signal } from '@angular/core'
import { FormsModule } from '@angular/forms'
import { NgIconComponent, provideIcons } from '@ng-icons/core'
import {
  iconoirNavArrowDown,
  iconoirSend,
  iconoirSparks
} from '@ng-icons/iconoir'
import { TranslatePipe, TranslateService } from '@ngx-translate/core'
import { MatDialog } from '@angular/material/dialog'
import { MatTooltipModule } from '@angular/material/tooltip'
import {
  ConfirmationDialogComponent,
  type CatalogRecord,
  EditorFacade
} from 'geonetwork-ui'
import { firstValueFrom } from 'rxjs'
import { toSignal } from '@angular/core/rxjs-interop'
import { Api } from '../../core/api/api'
import { generateMetadataForIntegrityLinkLlmGenerateMetadataIntlinkIdPost } from '../../core/api/functions'
import { LlmMetadataDataSource } from '../../core/api/models/llm-metadata-data-source'
import { IntegrityLinkStore } from '../../core/stores/integrity-link.store'
import { OperationToastStore } from '../../core/stores/operation-toast.store'
import { AiGenerationStore } from '../../core/stores/ai-generation.store'
import { marker } from '@biesbjerg/ngx-translate-extract-marker'

marker('footer.ai.regenerate')
marker('footer.ai.promptPlaceholder')
marker('footer.ai.send')
marker('footer.ai.customPrompt.title')
marker('footer.ai.appliesToFields')
marker('footer.ai.fieldStats')
marker('footer.ai.fieldStats.hint')
marker('footer.ai.field.title')
marker('footer.ai.field.abstract')
marker('footer.ai.field.keywords')
marker('footer.ai.field.topics')
marker('footer.ai.field.dateExtents')
marker('footer.ai.field.attributeTables')
marker('metadata.ai.confirmOverwrite.title')
marker('metadata.ai.confirmOverwrite.message')
marker('metadata.ai.confirmOverwrite.confirm')
marker('metadata.ai.confirmOverwrite.cancel')
marker('errors.operation.aiMetadataGeneration')
marker('info.operation.aiMetadataGeneration')

const LLM_METADATA_DATA_SOURCE_FINAL: LlmMetadataDataSource = 'final'

@Component({
  selector: 'app-ai-generate-button',
  imports: [NgIconComponent, TranslatePipe, FormsModule, MatTooltipModule],
  templateUrl: './ai-generate-button.component.html',
  providers: [
    provideIcons({
      iconoirNavArrowDown,
      iconoirSend,
      iconoirSparks
    })
  ]
})
export class AiGenerateButtonComponent {
  private api = inject(Api)
  private editor = inject(EditorFacade)
  private store = inject(IntegrityLinkStore)
  private matDialog = inject(MatDialog)
  private translate = inject(TranslateService)
  private operationToastStore = inject(OperationToastStore)
  private aiGenerationStore = inject(AiGenerationStore)

  isGeneratingAI = computed(
    () =>
      this.aiGenerationStore.generatingIntlinkId() !== null &&
      this.aiGenerationStore.generatingIntlinkId() === this.store.intlinkId()
  )
  aiDropdownOpen = signal(false)
  aiCustomPrompt = signal('')
  aiFieldStats = signal(false)
  disabled = input(false)

  readonly aiFieldLabelKeys = [
    'footer.ai.field.title',
    'footer.ai.field.abstract',
    'footer.ai.field.keywords',
    'footer.ai.field.topics',
    'footer.ai.field.dateExtents',
    'footer.ai.field.attributeTables'
  ]

  private changedSinceSave = toSignal(this.editor.changedSinceSave$, {
    initialValue: false
  })

  async onGenerateWithAI(extraContext?: string): Promise<void> {
    this.aiDropdownOpen.set(false)
    const intlinkId = this.store.intlinkId()
    if (!intlinkId) {
      console.error('No integrity link ID available')
      return
    }

    if (this.changedSinceSave()) {
      const dialogRef = this.matDialog.open(ConfirmationDialogComponent, {
        data: {
          title: this.translate.instant('metadata.ai.confirmOverwrite.title'),
          message: this.translate.instant(
            'metadata.ai.confirmOverwrite.message'
          ),
          confirmText: this.translate.instant(
            'metadata.ai.confirmOverwrite.confirm'
          ),
          cancelText: this.translate.instant(
            'metadata.ai.confirmOverwrite.cancel'
          ),
          focusCancel: 'cancel'
        }
      })
      const confirmed = await firstValueFrom(dialogRef.afterClosed())
      if (!confirmed) return
    }

    this.aiGenerationStore.start(intlinkId)

    try {
      const currentRecord: CatalogRecord | null = (await firstValueFrom(
        this.editor.record$
      )) as CatalogRecord | null

      const generatedMetadata = await this.api.invoke(
        generateMetadataForIntegrityLinkLlmGenerateMetadataIntlinkIdPost,
        {
          intlink_id: intlinkId,
          body: {
            extra_context: extraContext || null,
            field_stats: this.aiFieldStats(),
            data_source: LLM_METADATA_DATA_SOURCE_FINAL
          }
        }
      )

      // The user may have opened another record while the LLM was generating:
      // do not fill it with metadata generated for the previous one
      const recordAfterGeneration = (await firstValueFrom(
        this.editor.record$
      )) as CatalogRecord | null
      if (
        this.store.intlinkId() !== intlinkId ||
        recordAfterGeneration?.uniqueIdentifier !==
          currentRecord?.uniqueIdentifier
      ) {
        console.warn(
          'Record changed during AI generation, discarding generated metadata'
        )
        return
      }

      if (currentRecord) {
        this.editor.updateRecordField(
          'title',
          generatedMetadata.title || currentRecord.title
        )
        this.editor.updateRecordField(
          'abstract',
          generatedMetadata.abstract || currentRecord.abstract
        )
        this.editor.updateRecordField(
          'keywords',
          generatedMetadata.keywords.map((kw) => ({
            label: kw,
            type: 'theme'
          }))
        )
        this.editor.updateRecordField(
          'topics',
          generatedMetadata.topic_categories || []
        )
        // An extent without start date cannot be represented in gn-ui (start is required)
        const { start, end } = generatedMetadata.temporal_extent ?? {}
        if (start)
          this.editor.updateRecordField('temporalExtents', [
            end
              ? { start: new Date(start), end: new Date(end) }
              : { start: new Date(start) }
          ])
        const attributes = generatedMetadata.attribute_descriptions
        if (attributes?.length) {
          // Keep the name and description of the existing feature type, if any
          const featureType =
            'featureTypeDescriptions' in currentRecord
              ? currentRecord.featureTypeDescriptions?.[0]
              : undefined
          this.editor.updateRecordField('featureTypeDescriptions', [
            {
              ...featureType,
              name:
                featureType?.name ||
                this.store.integrityLink()?.final_table_name ||
                '',
              attributes: attributes.map((attribute) => ({
                name: attribute.name,
                type: attribute.type,
                description: attribute.description || undefined,
                values: attribute.values?.map((value) => ({ value }))
              }))
            }
          ])
        }

        this.operationToastStore.addAISuccess(
          'info.operation.aiMetadataGeneration'
        )
      }
    } catch (error) {
      console.error('Error generating metadata with AI:', error)
      this.operationToastStore.addError('aiMetadataGeneration')
    } finally {
      this.aiGenerationStore.finish(intlinkId)
    }
  }

  async onSendCustomPrompt(): Promise<void> {
    const prompt = this.aiCustomPrompt().trim()
    if (!prompt) return
    await this.onGenerateWithAI(prompt)
    this.aiCustomPrompt.set('')
  }

  toggleAiDropdown(): void {
    this.aiDropdownOpen.update((v) => !v)
  }
}
