# 自建备用：全部 job 在本仓自建 runner 执行，不消耗官方 runner 或 Actions Artifact 额度。
# 启用和切回规则见 docs/development-manual.md 的“六仓发布与 runner 切换”。
name: self-build

on:
  push:
    tags:
      - "v[0-9]*.[0-9]*.[0-9]*"
      # 不相交的只读前缀：重建/验证两架构并回读现有 Release，不写入或公开资产。
      - "verify-product-v*"

permissions:
  contents: write

# 使用 Node.js 24 运行 JS actions，避免 2026-06 后 Node 20 弃用警告
env:
  FORCE_JAVASCRIPT_ACTIONS_TO_NODE24: true

concurrency:
  group: product-release-${{ github.ref_name }}
  cancel-in-progress: false

jobs:
  prepare:
    if: github.event.deleted == false
    runs-on: [self-hosted, Linux, X64]
    outputs:
      release_id: ${{ steps.draft.outputs.release_id }}
      product_tag: ${{ steps.draft.outputs.product_tag }}
      source_sha: ${{ steps.draft.outputs.source_sha }}
    steps:
      # 检出当前 tag 绑定的发布脚本；不使用默认分支上的浮动实现。
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0
      # 核验产品 tag 与源码身份；发布创建草稿，只读请求要求已有公开 Release。
      - name: Create a source-bound draft release
        id: draft
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: python3 .github/scripts/release_assets.py prepare

  build-amd64:
    needs: prepare
    if: github.event.deleted == false
    runs-on: [self-hosted, Linux, X64]
    steps:
      # 检出本次请求绑定的发布编排，与冻结的产品源码分开。
      - name: Checkout publication orchestration
        uses: actions/checkout@v5
      # 按 prepare 输出的精确 SHA 检出产品源码；不使用浮动分支。
      - name: Checkout immutable product source
        uses: actions/checkout@v5
        with:
          ref: ${{ needs.prepare.outputs.source_sha }}
          path: source

      # 构建 AMD64 kubecli，不构建独立 tools；生成单文件、压缩包及各自 SHA256。
      - name: Build kubecli (amd64)
        working-directory: source
        env:
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: |
          python3 -c 'import platform; assert tuple(map(int, platform.libc_ver()[1].split("."))) <= (2, 28), "build ABI exceeds glibc 2.28"'
          python3 build.py --kubecli-only
          mv dist/kubecli dist/kubecli-amd64
          
          tar -czf dist/kubecli-amd64.tar.gz -C dist kubecli-amd64
          sha256sum dist/kubecli-amd64 > dist/kubecli-amd64.sha256
          sha256sum dist/kubecli-amd64.tar.gz > dist/kubecli-amd64.tar.gz.sha256

      # 在对应 CPU 上验证版本与 CLI；发布上传草稿，只读请求只校验构建结果，不写资产。
      - name: Verify native binary and upload immutable release assets
        working-directory: source
        env:
          PRODUCT_TAG: ${{ needs.prepare.outputs.product_tag }}
          PRODUCT_SOURCE_SHA: ${{ needs.prepare.outputs.source_sha }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          RELEASE_ID: ${{ needs.prepare.outputs.release_id }}
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: |
          trap 'rm -rf "$KUBEAUTO_LOG_DIR"' EXIT
          test "$(dist/kubecli-amd64 version --short)" = "$PRODUCT_TAG"
          dist/kubecli-amd64 version
          dist/kubecli-amd64 setup --help
          dist/kubecli-amd64 upgrade --help
          python3 ../.github/scripts/release_assets.py upload --arch amd64

      # 即使构建失败也回收本 job 专属临时日志，不清理其它任务。
      - name: Clean owned build logs
        if: always()
        env:
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: rm -rf "$KUBEAUTO_LOG_DIR"

  build-arm64:
    needs: prepare
    if: github.event.deleted == false
    runs-on: [self-hosted, Linux, ARM64]
    steps:
      # 检出本次请求绑定的发布编排，与冻结的产品源码分开。
      - name: Checkout publication orchestration
        uses: actions/checkout@v5
      # 按 prepare 输出的精确 SHA 检出产品源码；不使用浮动分支。
      - name: Checkout immutable product source
        uses: actions/checkout@v5
        with:
          ref: ${{ needs.prepare.outputs.source_sha }}
          path: source

      # 构建 ARM64 kubecli，不构建独立 tools；生成单文件、压缩包及各自 SHA256。
      - name: Build kubecli (arm64)
        working-directory: source
        env:
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: |
          python3 -c 'import platform; assert tuple(map(int, platform.libc_ver()[1].split("."))) <= (2, 28), "build ABI exceeds glibc 2.28"'
          python3 build.py --kubecli-only
          mv dist/kubecli dist/kubecli-arm64
          
          tar -czf dist/kubecli-arm64.tar.gz -C dist kubecli-arm64
          sha256sum dist/kubecli-arm64 > dist/kubecli-arm64.sha256
          sha256sum dist/kubecli-arm64.tar.gz > dist/kubecli-arm64.tar.gz.sha256

      # 在对应 CPU 上验证版本与 CLI；发布上传草稿，只读请求只校验构建结果，不写资产。
      - name: Verify native binary and upload immutable release assets
        working-directory: source
        env:
          PRODUCT_TAG: ${{ needs.prepare.outputs.product_tag }}
          PRODUCT_SOURCE_SHA: ${{ needs.prepare.outputs.source_sha }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          RELEASE_ID: ${{ needs.prepare.outputs.release_id }}
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: |
          trap 'rm -rf "$KUBEAUTO_LOG_DIR"' EXIT
          test "$(dist/kubecli-arm64 version --short)" = "$PRODUCT_TAG"
          dist/kubecli-arm64 version
          dist/kubecli-arm64 setup --help
          dist/kubecli-arm64 upgrade --help
          python3 ../.github/scripts/release_assets.py upload --arch arm64

      # 即使构建失败也回收本 job 专属临时日志，不清理其它任务。
      - name: Clean owned build logs
        if: always()
        env:
          KUBEAUTO_LOG_DIR: ${{ runner.temp }}/kubeauto-release-logs
        run: rm -rf "$KUBEAUTO_LOG_DIR"

  release:
    runs-on: [self-hosted, Linux, X64]
    needs: [prepare, build-amd64, build-arm64]
    steps:
      # 检出当前 tag 绑定的发布脚本；不使用默认分支上的浮动实现。
      - uses: actions/checkout@v5
      # 回读两架构八项资产并校验；发布全部通过才公开，只读请求绝不 PATCH。
      - name: Verify both archives and publish release
        env:
          PRODUCT_TAG: ${{ needs.prepare.outputs.product_tag }}
          PRODUCT_SOURCE_SHA: ${{ needs.prepare.outputs.source_sha }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          RELEASE_ID: ${{ needs.prepare.outputs.release_id }}
        run: python3 .github/scripts/release_assets.py finalize
