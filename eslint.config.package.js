// 打包专用 ESLint 配置：在主配置基础上，仅放行“声明了但未使用”类规则。
// 用途：scripts/package.ps1 打包时执行 `eslint . --config eslint.config.package.js`，
// 避免遗留的未使用变量（如临时 abort ref）阻断发版；其他规则仍按 error 报错并中断打包。
import base from './eslint.config.js'

export default [
  ...base,
  {
    rules: {
      '@typescript-eslint/no-unused-vars': 'off',
      // 兼容非 TS 解析器下的同名规则（如 @eslint/js 的 no-unused-vars）
      'no-unused-vars': 'off',
    },
  },
]
