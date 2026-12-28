package io.github.nelionix.transcriber;

interface SpeechEngine extends AutoCloseable {
    String recognize(float[] pcm) throws Exception;
}
