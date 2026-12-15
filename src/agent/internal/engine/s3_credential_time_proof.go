package engine

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/pem"
	"io"
	"os"
	"strconv"
)

const (
	repositoryTimeNonceHeader = "X-HFL-Lease-Time-Nonce"
	repositoryTimeProofHeader = "X-HFL-Lease-Time-Proof"
	repositoryTimeKeyFileEnv  = "HFL_MANAGED_STORAGE_TIME_PUBLIC_KEY_FILE"
	repositoryTimeProofDomain = "hfl-managed-storage-lease-time-v1\n"
)

func loadRepositoryTimeKey(path string) (ed25519.PublicKey, error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, errRepositoryTimeReference
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, 4097))
	if err != nil || len(data) > 4096 {
		return nil, errRepositoryTimeReference
	}
	block, rest := pem.Decode(data)
	if block == nil || block.Type != "PUBLIC KEY" || len(bytes.TrimSpace(rest)) != 0 {
		return nil, errRepositoryTimeReference
	}
	parsed, err := x509.ParsePKIXPublicKey(block.Bytes)
	key, ok := parsed.(ed25519.PublicKey)
	if err != nil || !ok {
		return nil, errRepositoryTimeReference
	}
	return key, nil
}

func newRepositoryTimeNonce() (string, error) {
	var random [32]byte
	if _, err := rand.Read(random[:]); err != nil {
		return "", errRepositoryTimeReference
	}
	return hex.EncodeToString(random[:]), nil
}

// The proof covers the exact response body, including both expiry timestamps
// and the secret-bearing fields. It is bound to the current lease and nonce.
func verifyRepositoryTimeProof(key ed25519.PublicKey, path, nonce, header string, status int, body []byte) bool {
	if len(key) != ed25519.PublicKeySize || len(header) != base64.RawURLEncoding.EncodedLen(ed25519.SignatureSize) {
		return false
	}
	sig, err := base64.RawURLEncoding.Strict().DecodeString(header)
	if err != nil {
		return false
	}
	prefix := repositoryTimeProofDomain + path + "\n" + nonce + "\n" + strconv.Itoa(status) + "\n"
	return ed25519.Verify(key, append([]byte(prefix), body...), sig)
}
