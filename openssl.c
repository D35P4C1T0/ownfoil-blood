// Narrow EVP bridge for the legacy Tinfoil wire format. Blood supplies the
// zero-padded buffer and public key. The random session key stays in OpenSSL's caller.
#include <limits.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/rsa.h>

int ownfoil_seal(const unsigned char *pem, size_t pem_len, unsigned char *wrapped,
                 size_t capacity, unsigned char *data, size_t len) {
    if (!pem_len || pem_len > INT_MAX || !len || len % 16 || len > INT_MAX - 16)
        return 0;
    unsigned char key[16], final[EVP_MAX_BLOCK_LENGTH];
    int written = 0, tail = 0, result = 0;
    BIO *bio = BIO_new_mem_buf(pem, (int)pem_len);
    EVP_PKEY *pub = bio ? PEM_read_bio_PUBKEY(bio, NULL, NULL, NULL) : NULL;
    EVP_PKEY_CTX *rsa = pub ? EVP_PKEY_CTX_new(pub, NULL) : NULL;
    EVP_CIPHER_CTX *aes = EVP_CIPHER_CTX_new();
    if (rsa && aes && EVP_PKEY_base_id(pub) == EVP_PKEY_RSA &&
        EVP_PKEY_bits(pub) >= 2048 && EVP_PKEY_get_size(pub) <= (int)capacity &&
        RAND_bytes(key, sizeof key) == 1 &&
        EVP_PKEY_encrypt_init(rsa) > 0 &&
        EVP_PKEY_CTX_set_rsa_padding(rsa, RSA_PKCS1_OAEP_PADDING) > 0 &&
        EVP_PKEY_CTX_set_rsa_oaep_md(rsa, EVP_sha256()) > 0 &&
        EVP_PKEY_CTX_set_rsa_mgf1_md(rsa, EVP_sha256()) > 0 &&
        EVP_PKEY_encrypt(rsa, wrapped, &capacity, key, sizeof key) > 0 &&
        EVP_EncryptInit_ex(aes, EVP_aes_128_ecb(), NULL, key, NULL) &&
        EVP_CIPHER_CTX_set_padding(aes, 0) &&
        EVP_EncryptUpdate(aes, data, &written, data, (int)len) &&
        written == (int)len && EVP_EncryptFinal_ex(aes, final, &tail) && !tail)
        result = (int)capacity;
    OPENSSL_cleanse(key, sizeof key);
    EVP_CIPHER_CTX_free(aes);
    EVP_PKEY_CTX_free(rsa);
    EVP_PKEY_free(pub);
    BIO_free(bio);
    return result;
}
