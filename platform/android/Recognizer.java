package io.github.nelionix.transcriber;

import ai.onnxruntime.*;
import java.util.*;

final class Recognizer implements SpeechEngine {
    private final OrtEnvironment env = OrtEnvironment.getEnvironment();
    private final OrtSession features, model;
    private final String[] vocabulary;
    private final String output;

    Recognizer(String path, byte[] graph, List<String> vocab) throws OrtException {
        vocabulary = new String[vocab.size()];
        for (String line : vocab) {
            int split = line.lastIndexOf(' ');
            vocabulary[Integer.parseInt(line.substring(split+1))] = line.substring(0,split);
        }
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            features = env.createSession(graph, options);
            try {
                model = env.createSession(path, options);
                output = model.getOutputNames().contains("e2e_log_probs") ? "e2e_log_probs" : "log_probs";
            } catch (OrtException failure) {
                features.close();
                throw failure;
            }
        }
    }

    @Override public String recognize(float[] pcm) throws OrtException {
        try (OnnxTensor wave = OnnxTensor.createTensor(env, new float[][]{pcm});
             OnnxTensor lengths = OnnxTensor.createTensor(env, new long[]{pcm.length})) {
            Map<String,OnnxTensor> in = new HashMap<>();
            in.put("waveforms",wave);
            in.put("waveforms_lens",lengths);
            try (OrtSession.Result frames = features.run(in)) {
                in.clear();
                in.put("features",(OnnxTensor)frames.get(0));
                in.put("feature_lengths",(OnnxTensor)frames.get(1));
                try (OrtSession.Result result = model.run(in,Collections.singleton(output))) {
                    float[][] scores = ((float[][][])result.get(0).getValue())[0];
                    StringBuilder text = new StringBuilder();
                    int last = -1;
                    for (float[] frame : scores) {
                        int best = 0;
                        for (int i=1;i<frame.length;i++) if (frame[i]>frame[best]) best=i;
                        if (best!=last && !vocabulary[best].equals("<blk>") && !vocabulary[best].equals("<unk>"))
                            text.append(vocabulary[best]);
                        last = best;
                    }
                    return text.toString().replace('▁',' ').trim();
                }
            }
        }
    }

    @Override public void close() throws OrtException {
        try { model.close(); } finally { features.close(); }
    }
}
