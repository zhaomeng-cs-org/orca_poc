<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'

const auth = useAuthStore()
const permission = usePermissionStore()

const scope = [
  'admin-svc：/api/v1/admin（控制面，JWT + RBAC）',
  'query-svc：/api/v1/query（数据面，独立进程）',
  'Alembic：cp_* / dp_* 三版基线迁移',
  'Redis：权限指纹缓存（smq:permfp:*）',
]

const nextMilestones = [
  'M1 数据源 / 语义层 / 指标管理',
  'M2 Agent + SSE + 发布',
  'M3 SQL 安全与执行',
]
</script>

<template>
  <section class="page">
    <h1>Smart Query 骨架（M0）</h1>
    <p class="muted">权限与审计全链路的基础设施已就绪，业务页面从 M1 开始。</p>

    <p v-if="auth.isAuthenticated" class="session">
      当前用户：<strong>{{ auth.user?.username }}</strong> · 租户：{{ auth.tenant?.code }} ·
      权限点：{{ permission.size }} 个 · <code>role:read</code>：{{
        permission.has('role:read') ? '有' : '无'
      }}
    </p>

    <h2>本里程碑内容</h2>
    <ul>
      <li v-for="item in scope" :key="item">{{ item }}</li>
    </ul>

    <h2>后续里程碑</h2>
    <ul>
      <li v-for="item in nextMilestones" :key="item">{{ item }}</li>
    </ul>
  </section>
</template>

<style scoped>
.page {
  max-width: 760px;
}
.muted {
  color: var(--muted);
}
.session {
  padding: 0.6rem 0.8rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 0.9rem;
}
ul {
  padding-left: 1.25rem;
  line-height: 1.9;
}
</style>
