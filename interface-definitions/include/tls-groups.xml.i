<!-- include start from tls-groups.xml.i -->
<leafNode name="tls-groups">
  <properties>
    <help>TLS key exchange groups, in order of preference (OpenSSL names)</help>
    <completionHelp>
      <list>X25519MLKEM768 SecP256r1MLKEM768 SecP384r1MLKEM1024 MLKEM512 MLKEM768 MLKEM1024 X25519 X448 P-256 P-384 P-521 ffdhe2048 ffdhe3072 ffdhe4096 ffdhe6144 ffdhe8192</list>
    </completionHelp>
    <valueHelp>
      <format>X25519MLKEM768</format>
      <description>Post-quantum hybrid: X25519 + ML-KEM-768 (what current browsers offer)</description>
    </valueHelp>
    <valueHelp>
      <format>SecP256r1MLKEM768</format>
      <description>Post-quantum hybrid: P-256 + ML-KEM-768</description>
    </valueHelp>
    <valueHelp>
      <format>SecP384r1MLKEM1024</format>
      <description>Post-quantum hybrid: P-384 + ML-KEM-1024</description>
    </valueHelp>
    <valueHelp>
      <format>MLKEM512 MLKEM768 MLKEM1024</format>
      <description>ML-KEM alone (post-quantum, not hybrid)</description>
    </valueHelp>
    <valueHelp>
      <format>X25519 X448 P-256 P-384 P-521</format>
      <description>Classical elliptic-curve groups</description>
    </valueHelp>
    <valueHelp>
      <format>ffdhe2048 ffdhe3072 ffdhe4096 ffdhe6144 ffdhe8192</format>
      <description>Classical finite-field Diffie-Hellman groups (RFC 7919)</description>
    </valueHelp>
    <constraint>
      <regex>(X25519MLKEM768|SecP256r1MLKEM768|SecP384r1MLKEM1024|MLKEM512|MLKEM768|MLKEM1024|X25519|X448|P-256|P-384|P-521|ffdhe2048|ffdhe3072|ffdhe4096|ffdhe6144|ffdhe8192)</regex>
    </constraint>
    <multi/>
  </properties>
</leafNode>
<!-- include end -->
