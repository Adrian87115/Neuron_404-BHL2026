using System.Collections.Generic;
using UnityEngine;

// Spins a drone model's propellers: every child named "Propeller..." turns about its own centre (the model's
// meshes keep their pivot at the drone's origin, so each one gets a pivot at its mesh centre first).
// Diagonal propellers turn the same way, neighbours the opposite way, like a real quadcopter.
public class DronePropellers : MonoBehaviour
{
    public float degreesPerSecond = 1500f;
    readonly List<Transform> pivots = new List<Transform>();

    void Start()
    {
        var props = new List<Transform>();
        foreach (Transform t in GetComponentsInChildren<Transform>(true))
            if (t.name.StartsWith("Propeller")) props.Add(t);
        props.Sort((a, b) => string.CompareOrdinal(a.name, b.name));
        foreach (Transform p in props)
        {
            var r = p.GetComponent<Renderer>();
            if (r == null) continue;
            var pivot = new GameObject(p.name + " pivot").transform;
            pivot.gameObject.layer = p.gameObject.layer;
            pivot.SetParent(p.parent, false);
            pivot.position = r.bounds.center;
            pivot.rotation = p.parent.rotation;
            p.SetParent(pivot, true);
            pivots.Add(pivot);
        }
    }

    void Update()
    {
        float step = degreesPerSecond * Time.deltaTime;
        for (int i = 0; i < pivots.Count; i++)
            pivots[i].Rotate(0f, i % 2 == 0 ? step : -step, 0f, Space.Self);
    }
}
