<script setup lang="ts">
import { inject, onMounted, ref } from 'vue'
import { api } from '../api/client'

const toast = inject<(t: string, e?: boolean) => void>('toast', () => {})
const st = ref<any>(null)
const health = ref<any>(null)
const loading = ref(true)

async function load() {
  loading.value = true
  try {
    const [s, h] = await Promise.all([api.settingsStatus(), api.health()])
    st.value = s
    health.value = h
  } catch (e: any) { toast(e?.message || '加载设置失败', true) }
  finally { loading.value = false }
}
onMounted(load)
</script>

<template>
  <div class="container">
    <div v-if="loading" class="empty">加载中…</div>
    <div v-else-if="st" style="display: flex; flex-direction: column; gap: 16px">
      <div class="alert info">
        只展示配置是否就绪与脱敏后的 Key 片段，不展示任何密钥明文。所有模型与底座配置均来自部署环境的环境变量（deploy/.env）。
      </div>

      <div class="settings-grid">
        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">RAG 底座</div><p class="card-sub">开源知识库平台</p></div>
            <span class="spacer"></span>
            <span class="pill" :class="health?.services?.rag_base_reachable ? 'green' : 'red'">{{ health?.services?.rag_base_reachable ? '在线' : '不可达' }}</span>
          </div>
          <div class="kv"><span class="k">平台</span><span class="v">FastGPT（开源版 v4.18.3）</span></div>
          <div class="kv"><span class="k">许可证</span><span class="v">Apache 2.0 + 附加条款（见 THIRD_PARTY_NOTICES）</span></div>
          <div class="kv"><span class="k">服务地址</span><span class="v mono">{{ st.rag_url }}</span></div>
          <div class="kv"><span class="k">API Key</span><span class="v">{{ st.rag_api_key_set ? '已配置' : '未配置' }}</span></div>
          <div class="kv"><span class="k">部署方式</span><span class="v">Docker Compose（12 容器，独立目录 base-stacks/fastgpt-run）</span></div>
          <div class="kv"><span class="k">显示模式</span><span class="v">{{ st.display_mode?.label || '—' }}<div class="muted small" style="font-weight: 400">{{ st.display_mode?.switch }}</div></span></div>
        </div>

        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">对话模型（LLM）</div><p class="card-sub">OpenAI 兼容接口</p></div>
            <span class="spacer"></span>
            <span class="pill" :class="st.llm.configured ? 'green' : 'red'">{{ st.llm.configured ? '已配置' : '未配置' }}</span>
          </div>
          <div class="kv"><span class="k">模型</span><span class="v mono">{{ st.llm.model || '—' }}</span></div>
          <div class="kv"><span class="k">接口地址</span><span class="v mono">{{ st.llm.base_url || '—' }}</span></div>
          <div class="kv"><span class="k">API Key</span><span class="v mono">{{ st.llm.api_key_masked || '未配置' }}</span></div>
          <div class="kv"><span class="k">温度 temperature</span><span class="v">{{ st.llm.temperature }}</span></div>
        </div>

        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">向量模型（Embedding）</div><p class="card-sub">混合检索的语义分支</p></div>
            <span class="spacer"></span>
            <span class="pill" :class="st.embedding.configured ? 'green' : 'red'">{{ st.embedding.configured ? '已配置' : '未配置' }}</span>
          </div>
          <div class="kv"><span class="k">模型</span><span class="v mono">{{ st.embedding.model || '—' }}</span></div>
          <div class="kv"><span class="k">接口地址</span><span class="v mono">{{ st.embedding.base_url || '—' }}</span></div>
          <div class="kv"><span class="k">API Key</span><span class="v mono">{{ st.embedding.api_key_masked || '未配置' }}</span></div>
          <div class="kv"><span class="k">向量维度</span><span class="v">{{ st.embedding.dim }}</span></div>
        </div>

        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">重排模型（Rerank）</div><p class="card-sub">对候选证据二次排序</p></div>
            <span class="spacer"></span>
            <span class="pill" :class="st.rerank.configured && st.rerank.enabled ? 'green' : 'amber'">{{ st.rerank.configured && st.rerank.enabled ? '已启用' : '未启用（降级为 RRF）' }}</span>
          </div>
          <div class="kv"><span class="k">模型</span><span class="v mono">{{ st.rerank.model || '—' }}</span></div>
          <div class="kv"><span class="k">API Key</span><span class="v mono">{{ st.rerank.api_key_masked || '未配置' }}</span></div>
          <div class="kv"><span class="k">检索参数</span><span class="v">召回 TOP_K={{ st.retrieval.top_k }} · 重排后 TOP_N={{ st.retrieval.rerank_top_n }}</span></div>
          <div class="kv"><span class="k">检索方式</span><span class="v">{{ st.retrieval.mode }}</span></div>
        </div>

        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">OCR 引擎</div><p class="card-sub">内嵌图片 / 扫描 PDF / 独立图片</p></div>
            <span class="spacer"></span>
            <span class="pill" :class="st.ocr.available ? 'green' : 'red'">{{ st.ocr.available ? '可用' : '不可用' }}</span>
          </div>
          <div class="kv"><span class="k">引擎</span><span class="v">{{ st.ocr.engine }}</span></div>
          <div class="kv"><span class="k">运行位置</span><span class="v">本机 CPU 推理，文本不出本机</span></div>
          <div class="kv"><span class="k">低置信度处理</span><span class="v">平均 &lt; 0.75 或最低 &lt; 0.5 标记人工核验</span></div>
        </div>

        <div class="card card-pad">
          <div class="row" style="margin-bottom: 8px">
            <div><div class="card-title">健康状态</div><p class="card-sub">实时检查</p></div>
            <span class="spacer"></span>
            <button class="btn btn-sm" @click="load">刷新</button>
          </div>
          <div class="kv"><span class="k">后端服务</span><span class="v"><span class="dot ok"></span>正常 · {{ health?.time?.replace('T', ' ').slice(0, 19) }}</span></div>
          <div class="kv"><span class="k">知识库文档</span><span class="v">{{ st.data.documents }} 篇</span></div>
          <div class="kv"><span class="k">切片总数</span><span class="v">{{ st.data.chunks }} 个</span></div>
          <div class="kv"><span class="k">数据目录</span><span class="v mono">{{ st.data.data_dir }}</span></div>
          <div class="kv"><span class="k">对话模型</span><span class="v">{{ st.llm.configured ? '已配置' : '未配置（问答将提示未配置）' }}</span></div>
          <div class="kv"><span class="k">向量模型</span><span class="v">{{ st.embedding.configured ? '已配置' : '未配置（入库会失败并提示）' }}</span></div>
          <div class="kv"><span class="k">重排模型</span><span class="v">{{ st.rerank.configured && st.rerank.enabled ? '已启用' : '未启用' }}</span></div>
          <div class="kv"><span class="k">FastGPT 底座</span><span class="v">{{ health?.services?.rag_base_reachable ? '在线' : '不可达' }}</span></div>
        </div>
      </div>
    </div>
    <div v-else class="empty">无法获取配置状态，请确认后端服务已启动。</div>
  </div>
</template>
