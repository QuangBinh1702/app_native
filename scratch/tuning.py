import os
import cv2
import numpy as np
import time
import requests
from typing import List, Dict, Any, Tuple

from vision_onnx import NativeOnnxFaceEngine
from embedding_store import EmbeddingStore
from env import NativeAppConfig
import config.settings as settings

# Configuration
DATA_DIR = "data"
TEMP_COLLECTION_PREFIX = "tuning_phase2_"
REGISTER_VIDEOS = ["dien.mp4", "hiep.mp4", "loc.mp4"]
TEST_FOLDERS = {
    "dien": "dien",
    "hiep": "hiep",
    "loc": "loc"
}
STRANGER_FOLDER = "nguoi_la"

def register_multi(engine, store, video_path, user_id, user_name, sample_count):
    cap = cv2.VideoCapture(video_path)
    embeddings = []
    frame_count = 0
    while len(embeddings) < sample_count:
        ok, frame = cap.read()
        if not ok: break
        frame_count += 1
        if frame_count % 5 != 0: continue
        faces = engine.detect_faces(frame)
        if len(faces) == 1 and faces[0]["embedding"] is not None:
            embeddings.append(faces[0]["embedding"])
    cap.release()
    for emb in embeddings:
        store.add_embedding(user_id, user_name, emb, model_name=engine.model_name)
    return len(embeddings) > 0

def run_tuning():
    cfg = NativeAppConfig()
    
    # Ranges
    recognizers = ["arcface"] # Stick to ArcFace as it was best
    det_thresholds = [0.3]
    k_neighbors = [3, 5, 7]
    min_votes_list = [2, 3, 4]
    match_thresholds = np.linspace(0.4, 0.8, 9) # 0.4, 0.45, ..., 0.8

    print(f"{'Model':<10} | {'K':<1} | {'V':<1} | {'Thresh':<6} | {'Det-F1':<8} | {'Cls-Acc':<8}")
    print("-" * 70)

    for rec in recognizers:
        for det_t in det_thresholds:
            settings.DETECTION_THRESHOLD = det_t
            engine = NativeOnnxFaceEngine(rec)
            
            coll_name = f"{TEMP_COLLECTION_PREFIX}{rec}_{str(det_t).replace('.','')}"
            # Reset collection
            requests.post(f"{cfg.chroma_http_base}/api/v1/collections/{coll_name}/delete")
            store = EmbeddingStore(cfg.chroma_host, cfg.chroma_port, coll_name)
            
            user_mapping = {}
            for i, video_file in enumerate(REGISTER_VIDEOS):
                name = video_file.split('.')[0]
                uid = i + 5000
                path = os.path.join(DATA_DIR, video_file)
                if register_multi(engine, store, path, uid, name, 20):
                    user_mapping[name] = uid

            # Collect test data
            test_data = []
            # Positives (Registered)
            for name, folder in TEST_FOLDERS.items():
                target_uid = user_mapping.get(name)
                path = os.path.join(DATA_DIR, folder)
                if not os.path.exists(path): continue
                for f in os.listdir(path):
                    if not f.lower().endswith(('.jpg', '.png', '.jpeg')): continue
                    img = cv2.imread(os.path.join(path, f))
                    faces = engine.detect_faces(img)
                    if faces and faces[0]["embedding"] is not None:
                        emb = np.asarray(faces[0]["embedding"]).flatten()
                        norm = np.linalg.norm(emb)
                        if norm > 0: emb /= norm
                        
                        resp = store._session.post(f"{store._base}/api/v1/collections/{store._collection_id}/query", json={
                            "query_embeddings": [emb.tolist()],
                            "n_results": 7,
                            "include": ["distances", "metadatas"]
                        })
                        data = resp.json()
                        matches = [{"uid": int(m["user_id"]), "dist": d} for m, d in zip(data["metadatas"][0], data["distances"][0])]
                        test_data.append({"type": "pos", "expected": target_uid, "matches": matches})

            # Negatives (Strangers)
            stranger_path = os.path.join(DATA_DIR, STRANGER_FOLDER)
            if os.path.exists(stranger_path):
                for f in os.listdir(stranger_path):
                    if not f.lower().endswith(('.jpg', '.png', '.jpeg')): continue
                    img = cv2.imread(os.path.join(stranger_path, f))
                    faces = engine.detect_faces(img)
                    if faces and faces[0]["embedding"] is not None:
                        emb = np.asarray(faces[0]["embedding"]).flatten()
                        norm = np.linalg.norm(emb)
                        if norm > 0: emb /= norm
                        
                        resp = store._session.post(f"{store._base}/api/v1/collections/{store._collection_id}/query", json={
                            "query_embeddings": [emb.tolist()],
                            "n_results": 7,
                            "include": ["distances", "metadatas"]
                        })
                        data = resp.json()
                        matches = [{"uid": int(m["user_id"]), "dist": d} for m, d in zip(data["metadatas"][0], data["distances"][0])]
                        test_data.append({"type": "neg", "matches": matches})

            # Grid Search
            best_det_f1 = -1
            best_overall_config = {}

            for k in k_neighbors:
                for v in min_votes_list:
                    if v > k: continue
                    for mt in match_thresholds:
                        tp_det = fp_det = tn_det = fn_det = 0
                        correct_cls = 0
                        total_pos_identified = 0
                        
                        for item in test_data:
                            sub = item["matches"][:k]
                            votes = {}
                            for m in sub:
                                uid = m["uid"]
                                votes[uid] = votes.get(uid, 0) + 1
                            
                            winner_uid = -1
                            max_v = 0
                            for uid, v_count in votes.items():
                                if v_count > max_v:
                                    max_v = v_count
                                    winner_uid = uid
                            
                            min_dist = min([m["dist"] for m in sub if m["uid"] == winner_uid]) if winner_uid != -1 else 2.0
                            is_identified = (max_v >= v and min_dist <= mt)
                            
                            if item["type"] == "pos":
                                if is_identified:
                                    tp_det += 1
                                    total_pos_identified += 1
                                    if winner_uid == item["expected"]:
                                        correct_cls += 1
                                else:
                                    fn_det += 1
                            else:
                                if is_identified: fp_det += 1
                                else: tn_det += 1
                        
                        # Detection F1
                        prec = tp_det/(tp_det+fp_det) if (tp_det+fp_det)>0 else 0
                        reca = tp_det/(tp_det+fn_det) if (tp_det+fn_det)>0 else 0
                        det_f1 = 2*(prec*reca)/(prec+reca) if (prec+reca)>0 else 0
                        
                        # Classification Accuracy (among identified positives)
                        cls_acc = correct_cls / total_pos_identified if total_pos_identified > 0 else 0
                        
                        if det_f1 > best_det_f1:
                            best_det_f1 = det_f1
                            best_overall_config = {"k": k, "v": v, "mt": mt, "f1": det_f1, "cls": cls_acc}
                            
                        # Print if good
                        if det_f1 > 0.8:
                            print(f"{rec:<10} | {k:<1} | {v:<1} | {mt:<6.2f} | {det_f1:<8.4f} | {cls_acc:<8.4f}")

            engine.release()

    print("-" * 70)
    print("BEST CONFIGURATION FOR DETECTION & CLASSIFICATION:")
    print(f"  K: {best_overall_config.get('k')}")
    print(f"  MinVotes: {best_overall_config.get('v')}")
    print(f"  Threshold: {best_overall_config.get('mt')}")
    print(f"  Detection F1: {best_overall_config.get('f1'):.4f}")
    print(f"  Classification Acc: {best_overall_config.get('cls'):.4f}")

if __name__ == "__main__":
    run_tuning()
