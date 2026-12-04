import { computed, toRef, toValue, type MaybeRefOrGetter } from 'vue'
import type { BackupSourceSnapshot } from '../lib/protectionBackupConfigApi'
import { useResourceCapabilities } from './useResourceCapabilities'

/** UI hints only: download endpoints recheck the snapshot configuration's grants. */
export function useSnapshotDownloadAccess(
  snapshot: MaybeRefOrGetter<Pick<BackupSourceSnapshot, 'backup_config_id'> | null | undefined>,
) {
  const configurationId = computed(() => {
    const id = Number(toValue(snapshot)?.backup_config_id)
    return Number.isSafeInteger(id) && id > 0 ? id : null
  })
  const capabilities = __HFL_EXTENSIONS_FRONTEND__
    ? useResourceCapabilities(computed(() => configurationId.value === null ? [] : [{
      resource_type: 'backup_config' as const,
      resource_id: configurationId.value,
    }]))
    : null

  return {
    // Keep the capability helper's call-time organization check, even before
    // the reactive session catches up with a stored organization switch.
    canDownload: toRef(() => !__HFL_EXTENSIONS_FRONTEND__ || (
      configurationId.value !== null
      && capabilities?.permitted('backup_config', configurationId.value, 'download_data') === true
    )),
    refresh: capabilities?.refresh ?? (() => Promise.resolve()),
  }
}
