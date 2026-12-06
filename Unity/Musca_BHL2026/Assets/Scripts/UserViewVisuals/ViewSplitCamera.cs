using UnityEngine;

// Says who a camera renders for, when ViewSplit's guess (screen = person, texture = machine) is wrong.
// Person: sees smoke, fire, debris and the detailed textures. Machine: the original, cheap scene.
[DisallowMultipleComponent]
[RequireComponent(typeof(Camera))]
public class ViewSplitCamera : MonoBehaviour
{
    public enum View { Person, Machine }

    public View view = View.Person;

    void OnEnable()
    {
        if (view == View.Machine)
        {
            Camera cam = GetComponent<Camera>();
            cam.cullingMask = ViewSplit.WithoutUserVisuals(cam.cullingMask);
        }
    }
}
