import os
import cv2
import numpy as np
from vision_onnx import NativeOnnxFaceEngine
from embedding_store import EmbeddingStore
from env import NativeAppConfig
import config.settings as settings

# Data to import
VIDEOS = {
    "Dien": {"file": "dien.mp4", "id": 1001},
    "Hiep": {"file": "hiep.mp4", "id": 1002},
    "Loc": {"file": "loc.mp4", "id": 1003}
}
DATA_DIR = "data"
SAMPLE_COUNT = 20

def main():
    cfg = NativeAppConfig()
    # Ensure fresh collection with Cosine metric
    import requests
    print(f"Resetting collection: {cfg.chroma_collection}")
    requests.post(f"{cfg.chroma_http_base}/api/v1/collections/{cfg.chroma_collection}/delete")
    
    print(f"Importing into collection: {cfg.chroma_collection}")
    store = EmbeddingStore(cfg.chroma_host, cfg.chroma_port, cfg.chroma_collection)
    
    # Use tuned recognizer
    engine = NativeOnnxFaceEngine(settings.RECOGNIZER_TYPE)
    
    for name, info in VIDEOS.items():
        video_path = os.path.join(DATA_DIR, info["file"])
        if not os.path.exists(video_path):
            print(f"Skipping {name}: {video_path} not found")
            continue
            
        print(f"Processing {name} (ID: {info['id']})...")
        cap = cv2.VideoCapture(video_path)
        count = 0
        frame_idx = 0
        
        while count < SAMPLE_COUNT:
            ok, frame = cap.read()
            if not ok: break
            frame_idx += 1
            if frame_idx % 5 != 0: continue
            
            faces = engine.detect_faces(frame)
            if len(faces) == 1 and faces[0]["embedding"] is not None:
                emb = np.asarray(faces[0]["embedding"]).flatten()
                store.add_embedding(info["id"], name, emb, model_name=engine.model_name)
                count += 1
                if count % 5 == 0:
                    print(f"  Captured {count}/{SAMPLE_COUNT} samples...")
        
        cap.release()
        print(f"✓ Finished {name}: {count} samples added.\n")

    engine.release()
    print("ALL DONE. You can now use these users in the app.")

if __name__ == "__main__":
    main()
