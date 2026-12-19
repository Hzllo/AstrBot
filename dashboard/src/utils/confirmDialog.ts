import { inject } from 'vue'

export type ConfirmDialogOptions = {
  title?: string
  message?: string
  cancelText?: string
  confirmText?: string
  /** Vuetify theme color of the confirm button, such as "error" for deletions; none by default. */
  color?: string
  signal?: AbortSignal
}

export type ConfirmDialogHandler = (options: ConfirmDialogOptions) => Promise<boolean>

export type ConfirmDialogCandidate = ConfirmDialogHandler | null | undefined

export function useConfirmDialog(): ConfirmDialogHandler | undefined {
  return inject<ConfirmDialogHandler | undefined>('$confirm', undefined)
}

export async function askForConfirmation(
  message: string,
  candidate?: ConfirmDialogCandidate,
  options: Omit<ConfirmDialogOptions, 'message'> = {}
): Promise<boolean> {
  if (options.signal?.aborted) return false
  const confirmDialog = candidate ?? undefined

  if (confirmDialog) {
    try {
      return await confirmDialog({ ...options, message })
    } catch {
      return false
    }
  }

  return window.confirm(message)
}
