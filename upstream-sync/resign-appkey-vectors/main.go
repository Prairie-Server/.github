// Command resign-appkey-vectors rebuilds the app-key test vectors after the
// protocol name was rebranded. The name is part of every signed and derived
// value, so replacing the text alone leaves signatures that no longer verify.
//
// It reads upstream's untouched vectors, proves each signature or sealed reply
// against upstream's protocol name, and writes the same case made with ours.
// Every seed used is a public test fixture from those files. Mutated cases keep
// the same mutation. It stops on any value it cannot explain.
//
// Usage: go run . <upstream v2 dir> <rebranded v2 dir to rewrite>
package main

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hkdf"
	"crypto/mldsa"
	"crypto/mlkem"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const pubLen = 1312

var (
	b64      = base64.RawURLEncoding
	purposes = []string{"introduce", "enroll", "redeem", "sign-in", "grant", "grant-redeem", "profile-set"}
	seeds    = map[string]*mldsa.PrivateKey{} // public key bytes -> private key
	newText  = map[string]string{}            // upstream value -> our value
	oldName  string
	newName  string
)

func must[T any](v T, err error) T {
	if err != nil {
		log.Fatalf("%v", err)
	}
	return v
}

func dec(s string) []byte { return must(b64.DecodeString(strings.ReplaceAll(s, "\n", ""))) }

func sign(k *mldsa.PrivateKey, input string) string {
	return b64.EncodeToString(append(k.PublicKey().Bytes(), must(k.SignDeterministic([]byte(input), nil))...))
}

func verifies(sig []byte, input string) bool {
	pub, err := mldsa.NewPublicKey(mldsa.MLDSA44(), sig[:pubLen])
	return err == nil && mldsa.Verify(pub, []byte(input), sig[pubLen:], nil) == nil
}

func walk(v any, f func(map[string]any)) {
	switch x := v.(type) {
	case map[string]any:
		f(x)
		for _, c := range x {
			walk(c, f)
		}
	case []any:
		for _, c := range x {
			walk(c, f)
		}
	}
}

// payloadOf returns the payload with any grant inside it re-signed.
func payloadOf(payload string) string {
	raw, err := b64.DecodeString(payload)
	if err != nil {
		return payload
	}
	var p struct {
		Grant map[string]any `json:"grant"`
	}
	if json.Unmarshal(raw, &p) != nil || p.Grant == nil {
		return payload
	}
	envelope(p.Grant)
	old := p.Grant["sig"].(string)
	repl, ok := newText[old]
	if !ok {
		log.Fatalf("grant signature not re-signed: %.12s", old)
	}
	out := b64.EncodeToString(bytes.Replace(raw, []byte(old), []byte(repl), 1))
	newText[payload] = out
	return out
}

func envelope(env map[string]any) {
	payload, ok := env["payload"].(string)
	if !ok {
		return
	}
	next := payloadOf(payload)
	for _, field := range []string{"sig", "device_sig"} {
		s, _ := env[field].(string)
		if len(s) < 4000 {
			continue // absent, or a case about a short signature
		}
		clean := strings.ReplaceAll(s, "\n", "")
		if newText[clean] == "" {
			sig := dec(clean)
			for _, p := range purposes {
				if !verifies(sig, oldName+"."+p+"."+payload) {
					continue
				}
				k := seeds[string(sig[:pubLen])]
				if k == nil {
					// Upstream did not publish this seed. These cases need
					// only a key other than the expected one, so use another
					// published test key.
					k = stranger(field, p)
					fmt.Printf("unpublished key: %s under %s now signed by another test key\n", field, p)
				}
				newText[clean] = sign(k, newName+"."+p+"."+next)
				break
			}
		}
	}
}

var named = map[string]*mldsa.PrivateKey{}

func stranger(field, purpose string) *mldsa.PrivateKey {
	if field == "device_sig" {
		return named["app"]
	}
	return named["device"]
}

func seedKey(s string) *mldsa.PrivateKey {
	k := must(mldsa.NewPrivateKey(mldsa.MLDSA44(), dec(s)))
	seeds[string(k.PublicKey().Bytes())] = k
	return k
}

func load(dir, name string) (string, map[string]any) {
	raw := must(os.ReadFile(filepath.Join(dir, name)))
	var v map[string]any
	if err := json.Unmarshal(raw, &v); err != nil {
		log.Fatal(err)
	}
	return string(raw), v
}

func cases(v map[string]any) []map[string]any {
	var out []map[string]any
	for _, c := range v["cases"].([]any) {
		out = append(out, c.(map[string]any))
	}
	return out
}

func str(m map[string]any, k string) string { s, _ := m[k].(string); return s }

// lf matches a value broken by an escaped line feed.
var lf = regexp.MustCompile(`"([A-Za-z0-9_-]+)\\n([A-Za-z0-9_-]+)"`)

// write applies the replacements to our copy, leaving every other byte alone.
func write(dir, name string) {
	path := filepath.Join(dir, name)
	text := string(must(os.ReadFile(path)))
	text = lf.ReplaceAllStringFunc(text, func(m string) string {
		p := lf.FindStringSubmatch(m)
		if n := newText[p[1]+p[2]]; n != "" {
			return `"` + n[:len(p[1])] + `\n` + n[len(p[1]):] + `"`
		}
		return m
	})
	// Tokens are matched whole; payload_json and signing_input hold them inside.
	text = regexp.MustCompile(`[A-Za-z0-9_-]{40,}`).ReplaceAllStringFunc(text, func(m string) string {
		if n := newText[m]; n != "" {
			return n
		}
		return m
	})
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		log.Fatal(err)
	}
}

func open(key, nonce, ct []byte) ([]byte, error) {
	return must(cipher.NewGCM(must(aes.NewCipher(key)))).Open(nil, nonce, ct, nil)
}

func seal(key, nonce, pt []byte) []byte {
	return must(cipher.NewGCM(must(aes.NewCipher(key)))).Seal(nil, nonce, pt, nil)
}

func sealed(v map[string]any) {
	type made struct{ old, new []byte }
	var valid []made
	for _, c := range cases(v) {
		s := c["sealed"].(map[string]any)
		ct, nonce, chal := dec(str(s, "ciphertext")), dec(str(s, "nonce")), dec(str(c, "challenge"))
		if newText[str(s, "ciphertext")] != "" {
			continue // the ciphertext of a case already remade
		}
		priv := must(mlkem.NewDecapsulationKey768(dec(str(c, "reply_private_key"))))
		epk := dec(str(s, "epk"))
		z := must(priv.Decapsulate(epk))
		full := bytes.Join([][]byte{z, epk, priv.EncapsulationKey().Bytes()}, nil)
		done := false
		for _, in := range [][]byte{full, z} {
			ok := must(hkdf.Key(sha256.New, in, chal, oldName+".reply", 32))
			pt, err := open(ok, nonce, ct)
			if err != nil {
				continue
			}
			nk := must(hkdf.Key(sha256.New, in, chal, newName+".reply", 32))
			nct := seal(nk, nonce, pt)
			newText[str(s, "ciphertext")] = b64.EncodeToString(nct)
			if k := str(c, "key"); k != "" {
				if k != b64.EncodeToString(ok) {
					log.Fatal("published reply key differs")
				}
				newText[k] = b64.EncodeToString(nk)
			}
			valid = append(valid, made{ct, nct})
			done = true
			break
		}
		if done {
			continue
		}
		for _, m := range valid { // a damaged copy: damage ours the same way
			if len(m.old) != len(ct) {
				continue
			}
			out, n := bytes.Clone(m.new), 0
			for i := range ct {
				if d := ct[i] ^ m.old[i]; d != 0 {
					out[i] ^= d
					n++
				}
			}
			if n == 1 {
				newText[str(s, "ciphertext")] = b64.EncodeToString(out)
				done = true
			}
		}
		if !done {
			log.Fatalf("sealed reply %q not explained", str(c, "name"))
		}
	}
}

func passkey(v map[string]any) {
	e := func(s string) string { return b64.EncodeToString([]byte(s)) }
	for _, c := range cases(v) {
		who := e(str(c, "server_id")) + "." + e(str(c, "account_id")) + "." + str(c, "person_key_id")
		derive := func(name string) (*mldsa.PrivateKey, string, string, string) {
			seed := must(hkdf.Key(sha256.New, dec(str(c, "prf")), dec(str(c, "record_id")), name+".admin.sign."+who, 32))
			k := must(mldsa.NewPrivateKey(mldsa.MLDSA44(), seed))
			tag := sha256.Sum256(append([]byte(name+".admin.tag."+who+"."), dec(str(c, "credential_id"))...))
			pub := sha256.Sum256(k.PublicKey().Bytes())
			return k, b64.EncodeToString(seed), b64.EncodeToString(tag[:]), b64.EncodeToString(pub[:])
		}
		_, seed, tag, key := derive(oldName)
		if seed != str(c, "seed") || tag != str(c, "tag") || key != str(c, "key") {
			log.Fatalf("passkey derivation differs: seed %v tag %v key %v", seed == str(c, "seed"), tag == str(c, "tag"), key == str(c, "key"))
		}
		k, nseed, ntag, nkey := derive(newName)
		newText[seed], newText[tag], newText[key] = nseed, ntag, nkey
		if !strings.HasPrefix(str(c, "input"), oldName+".") {
			log.Fatal("unexpected approval input")
		}
		if newText[str(c, "sig")] == "" {
			if !verifies(dec(str(c, "sig")), str(c, "input")) {
				log.Fatalf("approval %q does not verify", str(c, "name"))
			}
			newText[str(c, "sig")] = sign(k, newName+strings.TrimPrefix(str(c, "input"), oldName))
		}
	}
}

func main() {
	src, dst := os.Args[1], os.Args[2]
	_, signed := load(src, "signed-messages.json")
	_, ours := load(dst, "signed-messages.json")
	oldName, newName = str(signed, "protocol"), str(ours, "protocol")
	fmt.Println(oldName, "->", newName)
	for _, c := range cases(signed) {
		for _, f := range []string{"signer_private_key", "device_private_key", "grant_signer_private_key"} {
			if s := str(c, f); s != "" {
				k := seedKey(s)
				if f == "device_private_key" {
					named["device"] = k
				}
				if f == "signer_private_key" && str(c, "purpose") == "grant-redeem" {
					named["app"] = k
				}
			}
		}
	}
	walk(signed, envelope)
	walk(signed, func(m map[string]any) {
		for _, f := range []string{"sig", "device_sig"} {
			if s := strings.ReplaceAll(str(m, f), "\n", ""); len(s) >= 4000 && newText[s] == "" {
				log.Fatalf("signature not explained: %.16s in %v", s, m["name"])
			}
		}
	})
	_, sr := load(src, "sealed-reply.json")
	sealed(sr)
	_, pk := load(src, "passkey-approval.json")
	passkey(pk)
	for _, n := range []string{"signed-messages.json", "sealed-reply.json", "passkey-approval.json"} {
		write(dst, n)
	}
	fmt.Println("values remade:", len(newText))
}
