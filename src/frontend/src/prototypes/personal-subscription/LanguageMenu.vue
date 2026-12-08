<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElDropdown, ElDropdownItem, ElDropdownMenu } from 'element-plus'
import { Check, ChevronDown, Globe } from 'lucide-vue-next'
import 'element-plus/es/components/dropdown/style/css'

const { t, locale } = useI18n()
const open = ref(false)
const options = [
  { code: 'en', name: 'english', lang: 'en' },
  { code: 'zh', name: 'chinese', lang: 'zh-CN' },
] as const
const current = computed(() => locale.value === 'zh' ? options[1] : options[0])
const label = computed(() => `${t('language')}: ${t(current.value.name)}`)

function selectLanguage(code: unknown) {
  if (code === 'en' || code === 'zh') locale.value = code
}
</script>

<template>
  <ElDropdown
    class="subscription-language"
    trigger="click"
    placement="bottom-end"
    popper-class="subscription-language-popper"
    :hide-on-click="true"
    @visible-change="open = $event"
    @command="selectLanguage"
  >
    <button
      type="button"
      class="subscription-language-trigger"
      :title="label"
      :aria-label="label"
      aria-haspopup="menu"
      :aria-expanded="open"
    >
      <Globe aria-hidden="true" />
      <span :lang="current.lang">{{ t(current.name) }}</span>
      <ChevronDown class="subscription-language-chevron" :class="{ 'is-open': open }" aria-hidden="true" />
    </button>

    <template #dropdown>
      <ElDropdownMenu :aria-label="t('language')">
        <ElDropdownItem
          v-for="option in options"
          :key="option.code"
          :command="option.code"
          :class="{ 'is-selected': option.code === locale }"
          :aria-current="option.code === locale ? 'true' : undefined"
        >
          <span :lang="option.lang">{{ t(option.name) }}</span>
          <Check v-if="option.code === locale" :size="16" aria-hidden="true" />
        </ElDropdownItem>
      </ElDropdownMenu>
    </template>
  </ElDropdown>
</template>

<style>
.subscription-language.el-dropdown {
  flex: none;
  color: inherit;
}

.topbar .subscription-language-trigger {
  min-height: 32px;
  gap: 7px;
  padding: 5px 9px;
  border: 1px solid rgb(255 255 255 / 10%);
  border-radius: 8px;
  background: rgb(255 255 255 / 4.5%);
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
}

.topbar .subscription-language-trigger:hover,
.topbar .subscription-language-trigger:focus-visible,
.topbar .subscription-language-trigger[aria-expanded='true'] {
  border-color: rgb(255 255 255 / 18%);
  background: rgb(255 255 255 / 8%);
}

.subscription-language-chevron {
  opacity: 0.7;
  transition: transform 0.15s ease;
}

.subscription-language-chevron.is-open {
  transform: rotate(180deg);
}

.subscription-language-popper.el-popper.is-pure {
  --el-bg-color-overlay: #272633;
  --el-border-color-light: rgb(255 255 255 / 14%);
  --el-popper-border-radius: 10px;
  --el-box-shadow-light: 0 12px 32px rgb(0 0 0 / 34%);
  min-width: 180px;
  padding: 6px;
}

.subscription-language-popper .el-dropdown-menu {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0;
  background: transparent;
}

.subscription-language-popper .el-dropdown-menu__item {
  justify-content: space-between;
  gap: 22px;
  min-height: 36px;
  padding: 8px 10px;
  border-radius: 7px;
  color: rgb(255 255 255 / 82%);
  line-height: 1.35;
}

.subscription-language-popper .el-dropdown-menu__item:hover,
.subscription-language-popper .el-dropdown-menu__item:focus {
  background: rgb(255 255 255 / 8%);
  color: #fff;
}

.subscription-language-popper .el-dropdown-menu__item.is-selected {
  background: rgb(109 94 246 / 22%);
  color: #fff;
}

.subscription-language-popper .el-dropdown-menu__item.is-selected:hover,
.subscription-language-popper .el-dropdown-menu__item.is-selected:focus {
  background: rgb(109 94 246 / 30%);
}

.subscription-language-popper .el-dropdown-menu__item:focus-visible {
  outline: 2px solid #aea4ff;
  outline-offset: -2px;
}

.subscription-language-popper .el-dropdown-menu__item svg {
  margin: 0;
  color: #b9b0ff;
}

@media (max-width: 420px) {
  .topbar .subscription-language-trigger {
    gap: 4px;
    padding-inline: 6px;
  }

  .subscription-language-trigger svg:first-child {
    display: none;
  }
}
</style>
