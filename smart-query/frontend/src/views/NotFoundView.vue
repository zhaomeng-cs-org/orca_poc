<script setup lang="ts">
import { RouterLink } from 'vue-router'
</script>

<template>
  <section class="page">
    <h1>页面不存在</h1>
    <p class="muted">检查地址，或返回 <RouterLink to="/">概览</RouterLink>。</p>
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
