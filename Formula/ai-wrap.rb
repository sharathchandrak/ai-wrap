# Baseline Homebrew formula template — real standalone archive SHA-256 checksums
# are populated automatically by `.github/workflows/release.yml` starting with v1.4.0.
class AiWrap < Formula
  desc "Local-first AI development workflow orchestration (.ai-context/, MCP, local offload)"
  homepage "https://github.com/sharathchandrak/ai-wrap"
  version "1.4.0"
  license "MIT"

  on_macos do
    on_arm do
      url "https://github.com/sharathchandrak/ai-wrap/releases/download/v1.4.0/ai-wrap-1.4.0-macos-arm64.tar.gz"
      sha256 "REPLACE_WITH_MACOS_ARM64_SHA256"
    end
  end

  on_linux do
    on_intel do
      url "https://github.com/sharathchandrak/ai-wrap/releases/download/v1.4.0/ai-wrap-1.4.0-linux-x64.tar.gz"
      sha256 "REPLACE_WITH_LINUX_X64_SHA256"
    end
  end

  def install
    libexec.install Dir["*"]
    bin.install_symlink libexec/"ai-wrap"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/ai-wrap --version")
  end
end
