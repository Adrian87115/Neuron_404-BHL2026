using UnityEngine;

// Flickers the light of a fire. Lives on a user-only light (ViewSplit turns it off for drone cameras).
[RequireComponent(typeof(Light))]
public class FireFlicker : MonoBehaviour
{
    public float baseIntensity = 3f;
    public float baseRange = 6f;
    [Range(0f, 1f)] public float amount = 0.35f;
    public float speed = 7f;

    Light fireLight;
    Vector3 home;
    float seed;

    void Awake()
    {
        fireLight = GetComponent<Light>();
        home = transform.localPosition;
        seed = Random.value * 100f;
    }

    void Update()
    {
        float t = Time.time * speed;
        float n = Mathf.PerlinNoise(seed, t) * 0.7f + Mathf.PerlinNoise(seed + 13.7f, t * 2.3f) * 0.3f;   // 0..1
        float k = 1f + amount * (2f * n - 1f);
        fireLight.intensity = baseIntensity * k;
        fireLight.range = baseRange * (0.9f + 0.1f * k);
        transform.localPosition = home + 0.05f * baseRange * new Vector3(
            Mathf.PerlinNoise(seed + 3.1f, t * 0.5f) - 0.5f, 0f, Mathf.PerlinNoise(seed + 7.9f, t * 0.5f) - 0.5f);
    }
}
