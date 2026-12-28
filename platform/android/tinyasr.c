/* One worker owns the model and each file. No audio is written to disk. */
#include <jni.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>
#include "tinyasr.h"

#define JNI(name) Java_io_github_nelionix_transcriber_TinyASR_##name

/* Inputs are private, SHA-256 verified gzip files. Cap expansion even on disk errors. */
static unsigned char *unpack(JNIEnv *env, jstring path, size_t *size) {
    const char *name = (*env)->GetStringUTFChars(env, path, NULL);
    if (!name) return NULL;
    gzFile input = gzopen(name, "rb");
    (*env)->ReleaseStringUTFChars(env, path, name);
    if (!input) return NULL;
    const size_t block = 1024 * 1024;
    unsigned char *data = NULL;
    *size = 0;
    while (*size < 96 * block) {
        unsigned char *next = realloc(data, *size + block);
        if (!next) break;
        data = next;
        int n = gzread(input, data + *size, block);
        if (n < 0) break;
        *size += n;
        if (gzeof(input)) {
            gzclose(input);
            return data;
        }
        if (!n) break;
    }
    gzclose(input);
    free(data);
    return NULL;
}

JNIEXPORT jlong JNICALL JNI(load)(JNIEnv *env, jclass cls, jstring pack, jstring detector) {
    size_t n, m;
    unsigned char *weights = unpack(env, pack, &n);
    if (!weights) return 0;
    unsigned char *vad = unpack(env, detector, &m);
    tinyasr_models *model = vad ? tinyasr_load(weights, n, vad, m, NULL, 0) : NULL;
    free(vad);
    free(weights);
    return (jlong)model;
}

JNIEXPORT jlong JNICALL JNI(start)(JNIEnv *env, jclass cls, jlong model, jstring lang, jfloatArray pcm) {
    const char *code = (*env)->GetStringUTFChars(env, lang, NULL);
    if (!code) return 0;
    tinyasr_file *file = tinyasr_file_new((tinyasr_models *)model, code, 4, NULL, 0);
    (*env)->ReleaseStringUTFChars(env, lang, code);
    if (!file) return 0;
    jsize n = (*env)->GetArrayLength(env, pcm);
    jfloat *samples = (*env)->GetFloatArrayElements(env, pcm, NULL);
    if (!samples) {
        tinyasr_file_free(file);
        return 0;
    }
    tinyasr_file_push(file, samples, n);
    (*env)->ReleaseFloatArrayElements(env, pcm, samples, JNI_ABORT);
    tinyasr_file_finish(file);
    return (jlong)file;
}

/* Return standard UTF-8 bytes, not JNI modified UTF-8. */
JNIEXPORT jbyteArray JNICALL JNI(next)(JNIEnv *env, jclass cls, jlong file) {
    const char *text = tinyasr_file_next((tinyasr_file *)file);
    if (!text) return NULL;
    jsize n = (jsize)strlen(text);
    jbyteArray bytes = (*env)->NewByteArray(env, n);
    if (bytes) (*env)->SetByteArrayRegion(env, bytes, 0, n, (const jbyte *)text);
    return bytes;
}

JNIEXPORT void JNICALL JNI(finish)(JNIEnv *env, jclass cls, jlong file) {
    tinyasr_file_free((tinyasr_file *)file);
}

JNIEXPORT void JNICALL JNI(release)(JNIEnv *env, jclass cls, jlong model) {
    tinyasr_free((tinyasr_models *)model);
}
