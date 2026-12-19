import { inject, Injectable } from '@angular/core'
import { Api, ApiFnOptional } from '../api/api'

/**
 * Keeps API responses while navigating in the app; reloading the page fetches them again.
 */
@Injectable({ providedIn: 'root' })
export class ApiCacheStore {
  private api = inject(Api)
  private responses = new Map<unknown, Promise<unknown>>()

  get<P, R>(fn: ApiFnOptional<P, R>): Promise<R> {
    let response = this.responses.get(fn) as Promise<R> | undefined
    if (!response) {
      response = this.api.invoke(fn).catch((error: unknown) => {
        this.responses.delete(fn)
        throw error
      })
      this.responses.set(fn, response)
    }
    return response
  }

  invalidate<P, R>(fn: ApiFnOptional<P, R>): void {
    this.responses.delete(fn)
  }
}
