<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const username = ref('')
const password = ref('')

async function onSubmit(): Promise<void> {
  try {
    await auth.login(username.value, password.value)
    await router.push('/')
  } catch {
    // Error message is exposed through the store for the template.
  }
}
</script>

<template>
  <section class="page">
    <h1>登录管理面</h1>
    <p class="muted">M0 使用邮箱 + 密码登录，签发 HS256 JWT。</p>

    <form class="form" @submit.prevent="onSubmit">
      <label>
        邮箱 / 用户名
        <input v-model="username" type="text" autocomplete="username" required />
      </label>
      <label>
        密码
        <input v-model="password" type="password" autocomplete="current-password" required />
      </label>
      <button type="submit" :disabled="auth.loading">
        {{ auth.loading ? '登录中…' : '登录' }}
      </button>
      <p v-if="auth.error" class="error">{{ auth.error }}</p>
    </form>
  </section>
</template>

<style scoped>
.page {
  max-width: 380px;
}
.muted {
  color: var(--muted);
}
.form {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  margin-top: 1.25rem;
}
label {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  font-size: 0.9rem;
}
input {
  padding: 0.55rem 0.65rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  font: inherit;
  background: var(--surface);
}
button {
  padding: 0.6rem;
  border: none;
  border-radius: 8px;
  background: var(--primary);
  color: #fff;
  font: inherit;
  cursor: pointer;
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
.error {
  color: #c0392b;
  font-size: 0.85rem;
}
</style>
