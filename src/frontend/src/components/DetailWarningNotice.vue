<script setup lang="ts">
import { AlertTriangle } from 'lucide-vue-next'

defineProps<{ title: string; description: string }>()
</script>

<template>
  <div class="hfl-detail-warning" role="status">
    <AlertTriangle :size="16" class="hfl-detail-warning__icon" aria-hidden="true" />
    <div class="hfl-detail-warning__content">
      <p class="hfl-detail-warning__title">{{ title }}</p>
      <p class="hfl-detail-warning__description">{{ description }}</p>
    </div>
  </div>
</template>

<style scoped>
.hfl-detail-warning {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  margin: 12px 16px;
  background: var(--color-warning-light);
  border: 1px solid var(--color-warning-border);
  border-radius: 8px;
}
.hfl-detail-warning__icon {
  flex-shrink: 0;
  margin-top: 2px;
  color: var(--color-warning-text);
}
.hfl-detail-warning__content {
  min-width: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.hfl-detail-warning__title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 500;
}
.hfl-detail-warning__description {
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: 12px;
}
</style>
