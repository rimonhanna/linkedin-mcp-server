class LinkedinMcpServerSuite < Formula
  desc "MCP server giving AI assistants LinkedIn access through your own browser session"
  homepage "https://github.com/rimonhanna/linkedin-mcp-server"
  # Replaced on each release by the bump job with PyPI's hashed sdist URL.
  url "https://files.pythonhosted.org/packages/source/l/linkedin-mcp-server-suite/linkedin_mcp_server_suite-4.34.0.tar.gz"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"
  license "Apache-2.0"

  depends_on "python@3.13"

  # cryptography >= 49 publishes no Intel macOS wheels; building it needs Rust.
  on_macos do
    depends_on arch: :arm64
  end

  # watchfiles' prebuilt wheel has an @rpath install name and no header
  # padding, so Homebrew's rewrite to an absolute opt path cannot fit.
  # Python loads extension modules by file path; the name is never used.
  preserve_rpath

  def install
    python = formula_opt_bin("python@3.13")/"python3.13"
    system python, "-m", "venv", libexec
    # Not std_pip_args: those forbid dependencies and wheels, and patchright
    # ships only wheels. Native packages must arrive as wheels; only this
    # project's own sdist is built here.
    system libexec/"bin/python", "-m", "pip", "install", "--no-cache-dir",
           "--only-binary=cryptography,greenlet,pydantic-core,patchright",
           "--prefer-binary", buildpath
    bin.install_symlink libexec/"bin/linkedin-mcp-server-suite"
  end

  def caveats
    <<~EOS
      The Patchright Chromium browser downloads on first start into
      ~/.linkedin-mcp/patchright-browsers (not managed by Homebrew).
      MCP client config: "command": "#{opt_bin}/linkedin-mcp-server-suite"
      Sign in explicitly with: linkedin-mcp-server-suite --login
    EOS
  end

  test do
    assert_match "LinkedIn MCP Server",
                 shell_output("#{bin}/linkedin-mcp-server-suite --help")
    assert_match version.to_s, shell_output(
      "#{libexec}/bin/python -c 'from importlib.metadata import version; " \
      "print(version(\"linkedin-mcp-server-suite\"))'",
    )
  end
end
