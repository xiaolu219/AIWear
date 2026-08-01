<script setup>
/**
 * 登录/注册页面
 *
 * 功能：
 * 1. 支持邮箱验证码登录/注册；
 * 2. 支持用户名密码登录；
 * 3. 左侧自动轮播图片编辑、图片合并示例；
 * 4. 登录成功后保存用户认证信息；
 * 5. 根据 redirect 参数跳转回用户原本想访问的页面。
 */

import {
  computed,
  onMounted,
  onUnmounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { auth, sendCode } from '../services/api'
import { useAuthStore } from '../store/auth'

import logoIcon from '../assets/image/logo-bite.svg'
import banner1 from '../assets/image/login-banner1.png'
import banner2 from '../assets/image/login-banner2.png'

/**
 * 当前登录方式：
 * code：邮箱验证码登录；
 * password：用户名密码登录。
 */
const loginMethod = ref('code')

/**
 * 登录表单数据。
 */
const loginForm = reactive({
  account: '',
  password: '',
  verificationCode: '',
})

/**
 * Element Plus 表单实例。
 *
 * 用于执行表单校验和清除校验状态。
 */
const loginFormRef = ref(null)

/**
 * 登录请求是否正在执行。
 */
const isLoginLoading = ref(false)

/**
 * 发送验证码请求是否正在执行。
 */
const isSendCodeLoading = ref(false)

/**
 * 根据当前登录方式动态生成表单校验规则。
 */
const formRules = computed(() => {
  if (loginMethod.value === 'code') {
    return {
      account: [
        {
          required: true,
          message: '请输入邮箱',
          trigger: 'blur',
        },
        {
          validator: (_rule, value, callback) => {
            const email = value?.trim()

            // required 规则负责处理空值，这里无需重复报错
            if (!email) {
              callback()
              return
            }

            if (!email.includes('@')) {
              callback(new Error('请输入正确的邮箱'))
              return
            }

            callback()
          },
          trigger: 'blur',
        },
      ],
      verificationCode: [
        {
          required: true,
          message: '请输入验证码',
          trigger: 'blur',
        },
      ],
    }
  }

  return {
    account: [
      {
        required: true,
        message: '请输入用户名',
        trigger: 'blur',
      },
    ],
    password: [
      {
        required: true,
        message: '请输入密码',
        trigger: 'blur',
      },
      {
        min: 6,
        message: '密码最少6位',
        trigger: 'blur',
      },
    ],
  }
})

/**
 * 当前轮播图下标。
 */
const bannerCarouselIndex = ref(0)

/**
 * 登录页左侧轮播图列表。
 */
const loginBannerItems = computed(() => [
  {
    key: 'banner1',
    chipText: '图片编辑',
    img: banner1,
  },
  {
    key: 'banner2',
    chipText: '图片合并',
    img: banner2,
  },
])

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

/**
 * 左侧图片轮播定时器。
 */
let bannerCarouselTimer = null

/**
 * 页面挂载后，每5秒切换一次轮播图。
 */
onMounted(() => {
  bannerCarouselTimer = setInterval(() => {
    bannerCarouselIndex.value =
        (bannerCarouselIndex.value + 1) % loginBannerItems.value.length
  }, 5000)
})

/**
 * 页面卸载时清理定时器，避免内存泄漏。
 */
onUnmounted(() => {
  if (bannerCarouselTimer) {
    clearInterval(bannerCarouselTimer)
    bannerCarouselTimer = null
  }
})

/**
 * 切换登录方式时：
 * 1. 清空原表单数据；
 * 2. 清除之前产生的校验提示。
 */
watch(loginMethod, () => {
  loginForm.account = ''
  loginForm.password = ''
  loginForm.verificationCode = ''

  loginFormRef.value?.clearValidate()
})

/**
 * 发送邮箱验证码。
 */
const sendVerificationCode = async () => {
  try {
    // 发送验证码前，只校验邮箱字段
    await loginFormRef.value?.validateField('account')
  } catch {
    return
  }

  const email = loginForm.account.trim()

  if (!email.includes('@')) {
    ElMessage.warning('请输入邮箱账号后再发送验证码')
    return
  }

  try {
    isSendCodeLoading.value = true

    await sendCode(email)

    ElMessage.success('验证码已发送，请检查邮箱')
  } catch (error) {
    ElMessage.error(error?.message || '发送失败')
  } finally {
    isSendCodeLoading.value = false
  }
}

/**
 * 提交登录或注册请求。
 */
const submitLogin = async () => {
  try {
    // 校验当前登录方式对应的全部字段
    await loginFormRef.value?.validate()
  } catch {
    return
  }

  const account = loginForm.account.trim()
  const password = loginForm.password.trim()
  const verificationCode = loginForm.verificationCode.trim()

  try {
    isLoginLoading.value = true

    const { data } = await auth({
      account,

      // 根据登录方式，只提交对应参数
      password:
          loginMethod.value === 'password'
              ? password
              : undefined,

      verificationCode:
          loginMethod.value === 'code'
              ? verificationCode
              : undefined,
    })

    const result = data.data

    /**
     * 保存 Token 和用户信息。
     *
     * 后续请求可由 Pinia Store 或 Axios 拦截器读取 Token。
     */
    authStore.setAuth(result.token, {
      userId: result.userId,
      username: result.username,
      email: result.email,
    })

    /**
     * 用户访问受保护页面时，会被重定向到：
     *
     * /login?redirect=/edit
     *
     * 登录成功后再跳转回原目标页面。
     */
    const redirect = route.query.redirect
        ? String(route.query.redirect)
        : '/edit'

    await router.push(redirect)
  } catch (error) {
    ElMessage.error(error?.message || '登录失败')
  } finally {
    isLoginLoading.value = false
  }
}
</script>

<template>
  <div class="login">
    <div class="login-card">
      <!-- 左侧：项目功能轮播预览区 -->
      <section class="preview">
        <div class="preview-stage">
          <!--
            占位元素用于保持轮播区域的宽高比例，
            防止图片切换时页面布局发生跳动。
          -->
          <div
              class="preview-stage-sizer"
              aria-hidden="true"
          />

          <!--
            两张图片采用叠层方式渲染，
            通过 opacity 完成淡入淡出切换。
          -->
          <div
              v-for="(item, index) in loginBannerItems"
              :key="item.key"
              class="preview-hero preview-hero--layer"
              :class="{
              'preview-hero--active':
                index === bannerCarouselIndex,
            }"
              :style="{
              backgroundImage: `url(${item.img})`,
            }"
              role="img"
              :aria-hidden="
              index !== bannerCarouselIndex
            "
              :aria-label="item.chipText"
          />
        </div>

        <!-- 轮播图切换圆点 -->
        <div
            class="preview-dots"
            role="tablist"
            aria-label="预览切换"
        >
          <button
              v-for="(item, index) in loginBannerItems"
              :key="item.key"
              type="button"
              class="dot"
              :class="{
              'dot--active':
                index === bannerCarouselIndex,
            }"
              :aria-label="`切换到${item.chipText}`"
              @click="bannerCarouselIndex = index"
          />
        </div>
      </section>

      <!-- 右侧：登录与注册表单 -->
      <section class="panel">
        <!-- 项目品牌区域 -->
        <header class="brand">
          <div class="brand-logo">
            <img
                :src="logoIcon"
                class="brand-logo-icon"
                alt="小卢coding"
            />
          </div>

          <div class="brand-product">
            衣览无余
          </div>
        </header>

        <!-- 登录方式切换 -->
        <nav
            class="tabs"
            aria-label="登录方式"
        >
          <button
              type="button"
              class="tab"
              :class="{
              active: loginMethod === 'code',
            }"
              @click="loginMethod = 'code'"
          >
            验证码登录
          </button>

          <button
              type="button"
              class="tab"
              :class="{
              active: loginMethod === 'password',
            }"
              @click="loginMethod = 'password'"
          >
            密码登录
          </button>

          <!-- 当前选项底部紫色指示条 -->
          <span
              class="tabs-underline"
              :class="{
              'tabs-underline--right':
                loginMethod === 'password',
            }"
          />
        </nav>

        <div class="form">
          <el-form
              ref="loginFormRef"
              :model="loginForm"
              :rules="formRules"
              label-position="top"
              class="form-el"
          >
            <!-- 邮箱验证码登录 -->
            <div
                v-if="loginMethod === 'code'"
                class="form-content"
            >
              <el-form-item
                  prop="account"
                  class="form-item-custom"
              >
                <template #label>
                  <span class="field-label">
                    邮箱
                  </span>
                </template>

                <el-input
                    v-model="loginForm.account"
                    type="email"
                    placeholder="请输入邮箱"
                    clearable
                    maxlength="50"
                    class="input"
                />
              </el-form-item>

              <el-form-item
                  prop="verificationCode"
                  class="form-item-custom"
              >
                <template #label>
                  <span class="field-label">
                    验证码
                  </span>
                </template>

                <el-input
                    v-model="loginForm.verificationCode"
                    placeholder="请输入验证码"
                    clearable
                    maxlength="6"
                    class="input input-with-suffix"
                >
                  <template #suffix>
                    <button
                        type="button"
                        class="send-link send-link-suffix"
                        :disabled="isSendCodeLoading"
                        @click="sendVerificationCode"
                    >
                      {{
                        isSendCodeLoading
                            ? '发送中…'
                            : '获取验证码'
                      }}
                    </button>
                  </template>
                </el-input>
              </el-form-item>
            </div>

            <!-- 用户名密码登录 -->
            <div
                v-else
                class="form-content"
            >
              <el-form-item
                  prop="account"
                  class="form-item-custom"
              >
                <template #label>
                  <span class="field-label">
                    用户名
                  </span>
                </template>

                <el-input
                    v-model="loginForm.account"
                    placeholder="请输入用户名"
                    clearable
                    maxlength="32"
                    class="input"
                />
              </el-form-item>

              <el-form-item
                  prop="password"
                  class="form-item-custom"
              >
                <template #label>
                  <span class="field-label">
                    密码
                  </span>
                </template>

                <el-input
                    v-model="loginForm.password"
                    type="password"
                    placeholder="请输入密码"
                    show-password
                    clearable
                    maxlength="20"
                    class="input"
                />
              </el-form-item>
            </div>

            <!-- 登录/注册提交按钮 -->
            <button
                type="submit"
                class="submit"
                :disabled="isLoginLoading"
                @click.prevent="submitLogin"
            >
              {{
                isLoginLoading
                    ? '登录中…'
                    : '登录/注册'
              }}
            </button>
          </el-form>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
/* 登录页整体背景 */
.login {
  position: relative;
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;

  background:
      radial-gradient(
          1200px 680px at 70% 35%,
          rgba(150, 186, 255, 0.45),
          rgba(150, 186, 255, 0) 60%
      ),
      radial-gradient(
          900px 520px at 25% 70%,
          rgba(205, 172, 255, 0.55),
          rgba(205, 172, 255, 0) 62%
      ),
      linear-gradient(
          135deg,
          #eef3ff 0%,
          #f2eeff 42%,
          #eaf6ff 100%
      );

  padding: 56px 20px;
}

/* 登录卡片：左侧预览区 + 右侧表单区 */
.login-card {
  width: min(980px, 100%);
  display: grid;
  grid-template-columns: 430px minmax(0, 1fr);
  gap: 44px;

  padding: 34px 38px 34px 20px;

  background: rgba(255, 255, 255, 0.92);
  border: 1px solid rgba(255, 255, 255, 0.6);
  border-radius: 16px;
  box-shadow: 0 18px 60px rgba(28, 39, 56, 0.12);
  backdrop-filter: blur(10px);
}

/* ==================== 左侧预览区 ==================== */

.preview {
  position: relative;
  min-height: 520px;

  display: flex;
  flex-direction: column;
  justify-content: center;
}

.preview-stage {
  position: relative;
  width: 100%;
  display: grid;

  padding: 0 0 20px;
  overflow: hidden;

  background: #ffffff;
  border-radius: 14px;
}

/*
 * 占位元素与轮播图片放在同一个网格区域，
 * 用于稳定整个预览区的尺寸。
 */
.preview-stage > * {
  grid-area: 1 / 1;
}

.preview-stage-sizer {
  width: 100%;
  max-height: 500px;
  aspect-ratio: 920 / 1100;

  visibility: hidden;
  pointer-events: none;
}

.preview-hero {
  position: relative;
  width: 100%;
  height: auto;
  max-height: 500px;
  aspect-ratio: 920 / 1100;

  display: flex;
  align-items: flex-end;

  overflow: hidden;
  border-radius: 12px;
  box-shadow: none;

  background-size: contain;
  background-repeat: no-repeat;
  background-position: center;
}

/* 默认隐藏所有轮播图 */
.preview-hero--layer {
  align-self: stretch;
  justify-self: stretch;

  width: 100%;
  height: 100%;
  max-height: 500px;

  opacity: 0;
  pointer-events: none;
  transition: opacity 1s ease-in-out;
}

/* 只显示当前轮播图 */
.preview-hero--active {
  opacity: 1;
  pointer-events: auto;
}

.preview-hero::after {
  content: none;
}

/* 轮播指示点 */
.preview-dots {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;

  margin-top: 4px;
}

.dot {
  width: 6px;
  height: 6px;
  padding: 0;

  border: none;
  border-radius: 999px;
  background: rgba(119, 83, 255, 0.28);

  cursor: pointer;
  transition:
      width 0.18s ease,
      background-color 0.18s ease;
}

.dot--active {
  width: 18px;
  background: rgba(119, 83, 255, 0.85);
}

/* ==================== 右侧表单区 ==================== */

.panel {
  display: flex;
  flex-direction: column;
  padding-right: 8px;
}

/* 品牌区域 */
.brand {
  text-align: center;
}

.brand-logo {
  display: flex;
  align-items: center;
  justify-content: center;
}

.brand-logo-icon {
  width: 164px;
  height: 39px;
  object-fit: contain;
}

/*
 * 原代码中 margin-top、font-size 和 font-weight
 * 存在多次重复定义，这里统一保留最终有效值。
 */
.brand-product {
  margin-top: 60px;

  font-family:
      "DingTalk JinBuTi",
      "Microsoft YaHei",
      sans-serif;
  font-size: 28px;
  font-weight: 700;
  line-height: 1.4;
  letter-spacing: 0;

  color: #222222;
}

/* 登录方式标签 */
.tabs {
  position: relative;

  width: min(420px, 100%);
  display: grid;
  grid-template-columns: 1fr 1fr;

  margin: 42px auto 18px;

  border-bottom: 1px solid rgba(16, 24, 40, 0.08);
}

.tab {
  appearance: none;

  padding: 12px 0 14px;

  border: none;
  background: transparent;

  font-size: 14px;
  color: rgba(16, 24, 40, 0.45);

  cursor: pointer;
  transition: color 0.16s ease;
}

.tab:hover {
  color: rgba(16, 24, 40, 0.8);
}

.tab.active {
  color: rgba(16, 24, 40, 0.9);
  font-weight: 700;
}

/* 登录方式底部指示条 */
.tabs-underline {
  position: absolute;
  bottom: -1px;
  left: 50%;

  width: 50%;
  height: 2px;

  transform: translateX(-100%);

  background: #7b55ff;
  border-radius: 999px;

  transition: transform 0.22s ease;
}

.tabs-underline--right {
  transform: translateX(0);
}

/* 表单容器 */
.form {
  width: min(420px, 100%);
  margin: 0 auto;
}

.form-el {
  margin-bottom: 0;
}

/*
 * :deep() 用于修改 Element Plus 子组件内部样式。
 */
.form-item-custom :deep(.el-form-item__label) {
  height: auto;
  line-height: 1.4;
  padding-bottom: 10px;
}

.form-item-custom :deep(.el-form-item__content) {
  line-height: 1.4;
}

.form-item-custom :deep(.el-form-item__error) {
  padding-top: 4px;
}

.form-content {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.field-label {
  font-size: 13px;
  font-weight: 700;
  color: rgba(16, 24, 40, 0.76);
}

/* 输入框 */
.input {
  width: 100%;
}

.input :deep(.el-input__wrapper) {
  height: 40px;
  padding: 0 12px;

  border: 1px solid rgba(16, 24, 40, 0.14);
  border-radius: 8px;
  box-shadow: none;

  background: rgba(255, 255, 255, 0.85);

  font-size: 14px;
  color: rgba(16, 24, 40, 0.88);

  transition:
      border-color 0.18s ease,
      box-shadow 0.18s ease,
      background-color 0.18s ease;
}

.input :deep(.el-input__wrapper:hover),
.input :deep(.el-input__wrapper.is-focus) {
  border-color: rgba(123, 85, 255, 0.9);
  box-shadow: 0 0 0 3px rgba(123, 85, 255, 0.14);
  background: #ffffff;
}

.input :deep(.el-input__inner::placeholder) {
  color: rgba(16, 24, 40, 0.32);
}

/* 获取验证码按钮 */
.send-link {
  appearance: none;
  flex-shrink: 0;

  padding: 0;

  border: none;
  background: transparent;

  font-size: 12px;
  font-weight: 700;
  color: rgba(123, 85, 255, 0.95);
  white-space: nowrap;

  cursor: pointer;
}

.send-link:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 验证码按钮位于输入框 suffix 插槽中 */
.input-with-suffix :deep(.el-input__suffix) {
  padding-right: 4px;
}

.send-link-suffix {
  height: 24px;
  margin-left: 4px;
  padding: 0 4px;
  line-height: 24px;
}

/* 登录/注册提交按钮 */
.submit {
  width: 100%;
  height: 44px;
  margin-top: 18px;

  border: none;
  border-radius: 10px;

  background: linear-gradient(
      180deg,
      #7b55ff,
      #6b3cff
  );

  color: #ffffff;
  font-size: 15px;
  font-weight: 800;
  letter-spacing: 0.5px;

  cursor: pointer;
  transition:
      transform 0.1s ease,
      filter 0.18s ease,
      opacity 0.18s ease;
}

.submit:hover:not(:disabled) {
  filter: brightness(1.03);
}

.submit:active:not(:disabled) {
  transform: translateY(1px);
}

.submit:disabled {
  opacity: 0.75;
  cursor: not-allowed;
}

/* ==================== 响应式布局 ==================== */

@media (max-width: 980px) {
  .login-card {
    grid-template-columns: 1fr;
    gap: 26px;
    padding: 26px 20px;
  }

  .preview {
    min-height: auto;
  }

  .preview-stage {
    padding: 16px;
  }

  .preview-stage-sizer,
  .preview-hero,
  .preview-hero--layer {
    height: 280px;
    max-height: none;
  }
}

@media (max-width: 480px) {
  .brand-product {
    font-size: 26px;
  }
}
</style>
