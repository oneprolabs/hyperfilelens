<script setup lang="ts">
import { ElTag } from 'element-plus'

defineProps<{ tone: 'neutral' | 'info' | 'warning' | 'success' | 'danger'; productTable?: boolean }>()
</script>

<template>
  <ElTag v-if="productTable" :type="tone === 'neutral' ? 'info' : tone" :class="{ 'hfl-tag--neutral': tone === 'neutral' }" size="small"><slot /></ElTag>
  <span v-else class="billing-state" :class="tone"><slot /></span>
</template>
