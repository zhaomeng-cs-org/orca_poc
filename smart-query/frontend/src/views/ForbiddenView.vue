<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
const needed = typeof route.query.need === 'string' ? route.query.need : ''
</script>

<template>
  <section class="page">
    <h1>无访问权限</h1>
    <p class="muted">
      当前账号缺少<code v-if="needed">{{ needed }}</code
      ><span v-else>所需</span>权限，请联系管理员授权。
    </p>
  </section>
</template>

<style scoped>
.page {
  max-width: 520px;
}
.muted {
  color: var(--muted);
}
</style>
