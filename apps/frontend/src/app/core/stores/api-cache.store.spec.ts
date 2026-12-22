import { TestBed } from '@angular/core/testing'
import { Api } from '../api/api'
import { listGroupsDataGroupsGet } from '../api/functions'
import { ApiCacheStore } from './api-cache.store'

describe('ApiCacheStore', () => {
  let invoke: ReturnType<typeof vi.fn>
  let store: ApiCacheStore

  beforeEach(() => {
    invoke = vi.fn().mockResolvedValue([{ id: '1', label: 'Group' }])
    TestBed.configureTestingModule({
      providers: [{ provide: Api, useValue: { invoke } }]
    })
    store = TestBed.inject(ApiCacheStore)
  })

  it('reuses the response until invalidated', async () => {
    await store.get(listGroupsDataGroupsGet)
    await store.get(listGroupsDataGroupsGet)
    expect(invoke).toHaveBeenCalledTimes(1)

    store.invalidate(listGroupsDataGroupsGet)
    await store.get(listGroupsDataGroupsGet)
    expect(invoke).toHaveBeenCalledTimes(2)
  })

  it('does not keep a failed call', async () => {
    invoke.mockRejectedValueOnce(new Error('boom'))
    await expect(store.get(listGroupsDataGroupsGet)).rejects.toThrow('boom')
    await store.get(listGroupsDataGroupsGet)
    expect(invoke).toHaveBeenCalledTimes(2)
  })
})
