// Spawns random trees / poles / buildings inside a patrol arena each episode,
// so the policy learns to avoid obstacles (the classical expert does not).
using System.Collections.Generic;
using UnityEngine;

public class ObstacleSpawner : MonoBehaviour
{
    public GameObject[] prefabs;            // e.g. tree, pylon, building (with colliders)
    public Vector2Int countRange = new Vector2Int(0, 25);
    public Vector2 heightRange = new Vector2(5f, 45f);
    public float keepClearRadius = 15f;     // around the drone's start position
    readonly List<GameObject> spawned = new List<GameObject>();

    public void Respawn(Rect area, Vector3 start)
    {
        foreach (var g in spawned) Destroy(g);
        spawned.Clear();
        if (prefabs == null || prefabs.Length == 0) return;
        int n = Random.Range(countRange.x, countRange.y + 1);
        for (int i = 0; i < n; i++)
        {
            Vector3 p = new Vector3(Random.Range(area.xMin, area.xMax), 0f, Random.Range(area.yMin, area.yMax));
            if (Vector2.Distance(new Vector2(p.x, p.z), new Vector2(start.x, start.z)) < keepClearRadius) continue;
            if (Physics.Raycast(p + Vector3.up * 1000f, Vector3.down, out RaycastHit hit, 2000f)) p.y = hit.point.y;
            var g = Instantiate(prefabs[Random.Range(0, prefabs.Length)], p,
                                Quaternion.Euler(0f, Random.Range(0f, 360f), 0f), transform);
            float h = Random.Range(heightRange.x, heightRange.y);
            g.transform.localScale = new Vector3(g.transform.localScale.x, h, g.transform.localScale.z);
            spawned.Add(g);
        }
    }
}
